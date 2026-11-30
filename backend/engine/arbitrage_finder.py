"""Multi-dimensional arbitrage discovery engine: 8 strategies including Cross-Venue Funding & Cash-and-Carry."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from backend.engine.evaluator import (
    compute_opportunity_score,
    estimate_window_duration,
    evaluate_two_leg_arbitrage,
)
from backend.models.arbitrage import (
    ArbLeg,
    ArbStrategyType,
    ArbitrageOpportunity,
    MarketRegime,
    ProfitBreakdown,
)
from backend.models.market import MarketMatrix, NormalizedQuote


@dataclass
class _DirectedEdge:
    from_asset: str
    to_asset: str
    side: str
    quote: NormalizedQuote
    rate: float
    fee_bps: float


@dataclass
class PerpFundingQuote:
    venue_id: str
    venue_name: str
    symbol: str
    mark_price: float
    funding_rate_8h: float


class ArbitrageDiscoveryEngine:
    def __init__(self, config: Dict[str, Any]) -> None:
        self.config = config
        self.chains_config = config.get("chains", {})

    def detect_market_regime(self, matrix: MarketMatrix) -> MarketRegime:
        dispersions_bps: List[float] = []
        for quotes in matrix.quotes_by_symbol.values():
            if len(quotes) < 2:
                continue
            mids = [q.mid_price for q in quotes if q.mid_price > 0]
            if len(mids) >= 2:
                lo, hi = min(mids), max(mids)
                dispersions_bps.append(((hi - lo) / lo) * 10_000.0)
        if not dispersions_bps:
            return MarketRegime.CALM
        avg_disp = sum(dispersions_bps) / len(dispersions_bps)
        if avg_disp > 80.0:
            return MarketRegime.EXTREME
        if avg_disp > 25.0:
            return MarketRegime.VOLATILE
        return MarketRegime.CALM

    def discover_all(
        self,
        matrix: MarketMatrix,
        notional_usd: float = 10_000.0,
        min_net_profit_usd: float = 1.0,
        min_net_roi_bps: float = 2.0,
        include_triangular: bool = True,
        perp_quotes: Optional[List[PerpFundingQuote]] = None,
        anchor_assets: Tuple[str, ...] = ("USDT", "USDC", "USD"),
    ) -> List[ArbitrageOpportunity]:
        regime = self.detect_market_regime(matrix)
        opportunities: List[ArbitrageOpportunity] = []

        opportunities.extend(
            self._find_pairwise_opportunities(matrix, notional_usd, min_net_profit_usd, min_net_roi_bps, regime)
        )
        opportunities.extend(
            self._find_stablecoin_peg_opportunities(matrix, notional_usd, min_net_profit_usd, min_net_roi_bps, regime)
        )
        if include_triangular:
            opportunities.extend(
                self._find_triangular_opportunities(
                    matrix, notional_usd, min_net_profit_usd, min_net_roi_bps, anchor_assets, regime
                )
            )
        if perp_quotes:
            opportunities.extend(
                self._find_spot_perp_funding(matrix, perp_quotes, notional_usd, min_net_profit_usd, regime)
            )
            opportunities.extend(
                self._find_cross_venue_funding_spread(perp_quotes, notional_usd, min_net_profit_usd, regime)
            )
            opportunities.extend(
                self._find_cash_and_carry_basis(matrix, perp_quotes, notional_usd, min_net_profit_usd, regime)
            )

        opportunities.sort(key=lambda o: (o.opportunity_score, o.profit.net_profit_usd), reverse=True)
        for idx, opp in enumerate(opportunities, start=1):
            opp.rank = idx
        return opportunities

    def _find_pairwise_opportunities(
        self,
        matrix: MarketMatrix,
        notional_usd: float,
        min_net_profit_usd: float,
        min_net_roi_bps: float,
        regime: MarketRegime,
    ) -> List[ArbitrageOpportunity]:
        results: List[ArbitrageOpportunity] = []
        for symbol, quotes in matrix.quotes_by_symbol.items():
            if len(quotes) < 2:
                continue
            for i, buy_q in enumerate(quotes):
                for j, sell_q in enumerate(quotes):
                    if i == j or buy_q.venue_id == sell_q.venue_id:
                        continue
                    opp = evaluate_two_leg_arbitrage(
                        opportunity_id=f"pair:{symbol}:{buy_q.venue_id}->{sell_q.venue_id}",
                        buy_quote=buy_q,
                        sell_quote=sell_q,
                        notional_usd=notional_usd,
                        chains_config=self.chains_config,
                        regime=regime,
                    )
                    if opp and opp.profit.net_profit_usd >= min_net_profit_usd and opp.profit.net_roi_bps >= min_net_roi_bps:
                        results.append(opp)
        return results

    def _find_stablecoin_peg_opportunities(
        self,
        matrix: MarketMatrix,
        notional_usd: float,
        min_net_profit_usd: float,
        min_net_roi_bps: float,
        regime: MarketRegime,
    ) -> List[ArbitrageOpportunity]:
        by_base: Dict[str, List[NormalizedQuote]] = {}
        for quotes in matrix.quotes_by_symbol.values():
            for q in quotes:
                if q.quote_asset in ("USDT", "USDC", "USD"):
                    by_base.setdefault(q.base_asset, []).append(q)

        results: List[ArbitrageOpportunity] = []
        for base, quotes in by_base.items():
            for buy_q in quotes:
                for sell_q in quotes:
                    if buy_q.quote_asset == sell_q.quote_asset:
                        continue
                    opp = evaluate_two_leg_arbitrage(
                        opportunity_id=f"peg:{base}:{buy_q.venue_id}({buy_q.quote_asset})->{sell_q.venue_id}({sell_q.quote_asset})",
                        buy_quote=buy_q,
                        sell_quote=sell_q,
                        notional_usd=notional_usd,
                        chains_config=self.chains_config,
                        regime=regime,
                        strategy_override=ArbStrategyType.STABLECOIN_PEG,
                    )
                    if opp and opp.profit.net_profit_usd >= min_net_profit_usd and opp.profit.net_roi_bps >= min_net_roi_bps:
                        opp.title = f"稳定币脱锚 {base} ({buy_q.quote_asset}→{sell_q.quote_asset}): {buy_q.venue_name} → {sell_q.venue_name}"
                        results.append(opp)
        return results

    def _perp_trade_url(self, venue_id: str, symbol: str) -> str:
        base = symbol.split("/")[0]
        if venue_id == "hyperliquid":
            return f"https://app.hyperliquid.xyz/trade/{base}"
        return f"https://www.binance.com/en/futures/{base}USDT"

    def _find_spot_perp_funding(
        self,
        matrix: MarketMatrix,
        perp_quotes: List[PerpFundingQuote],
        notional_usd: float,
        min_net_profit_usd: float,
        regime: MarketRegime,
    ) -> List[ArbitrageOpportunity]:
        results: List[ArbitrageOpportunity] = []
        for pq in perp_quotes:
            if pq.funding_rate_8h <= 0:
                continue
            spot_list = [q for q in matrix.quotes_by_symbol.get(pq.symbol, []) if q.has_executable_depth("BUY", notional_usd)]
            if not spot_list:
                continue
            best_spot = min(spot_list, key=lambda q: q.ask_price)
            eff_buy, slip_bps = best_spot.effective_buy_price(notional_usd)
            basis_bps = ((pq.mark_price - eff_buy) / eff_buy) * 10_000.0
            funding_bps = pq.funding_rate_8h * 9.0 * 10_000.0
            gross_bps = basis_bps + funding_bps
            gross_profit = notional_usd * (gross_bps / 10_000.0)
            trading_fees = notional_usd * ((best_spot.taker_fee_bps + 5.0) / 10_000.0) * 2.0
            slippage_cost = notional_usd * (slip_bps / 10_000.0)
            net_profit = gross_profit - trading_fees - slippage_cost - best_spot.gas_cost_usd
            if net_profit < min_net_profit_usd:
                continue
            net_roi_bps = (net_profit / notional_usd) * 10_000.0
            depth = best_spot.available_book_quote("BUY")
            legs = [
                ArbLeg(1, best_spot.venue_id, best_spot.venue_name, best_spot.venue_type.value, best_spot.symbol, "BUY",
                       best_spot.quote_asset, best_spot.base_asset, best_spot.ask_price, eff_buy, round(slip_bps, 2),
                       best_spot.taker_fee_bps, round(trading_fees / 2, 4), best_spot.gas_cost_usd, best_spot.chain,
                       best_spot.liquidity_usd, round(depth, 2), best_spot.trade_url),
                ArbLeg(2, f"{pq.venue_id}_perp", f"{pq.venue_name} Perp", "CEX", pq.symbol, "SHORT_PERP",
                       best_spot.base_asset, best_spot.quote_asset, pq.mark_price, pq.mark_price, 1.0,
                       5.0, round(trading_fees / 2, 4), 0.0, None, 500_000.0, 500_000.0, self._perp_trade_url(pq.venue_id, pq.symbol)),
            ]
            profit = ProfitBreakdown(
                round(notional_usd, 2), round(gross_bps, 2), round(gross_profit, 4),
                round(trading_fees, 4), round(slippage_cost, 4), round(best_spot.gas_cost_usd, 4),
                0.0, round(net_profit, 4), round(net_roi_bps, 2), round(net_roi_bps / 100.0, 4),
            )
            window = estimate_window_duration(ArbStrategyType.SPOT_PERP_FUNDING, legs, gross_bps, self.chains_config)
            max_cap = round(min(depth, 500_000.0), 2)
            score = compute_opportunity_score(profit, window, max_cap, ArbStrategyType.SPOT_PERP_FUNDING, [], regime=regime)
            results.append(
                ArbitrageOpportunity(
                    opportunity_id=f"perp:{pq.symbol}:{best_spot.venue_id}+{pq.venue_id}",
                    strategy_type=ArbStrategyType.SPOT_PERP_FUNDING,
                    title=f"期现资金费率 {pq.symbol}: 买现货({best_spot.venue_name}) + 空永续({pq.venue_name} {pq.funding_rate_8h*100:.3f}%/8h)",
                    path_summary=f"Long Spot {best_spot.venue_id} + Short Perp {pq.venue_id}",
                    legs=legs, profit=profit, window=window, max_executable_usd=max_cap,
                    opportunity_score=score, market_regime=regime,
                )
            )
        return results

    def _find_cross_venue_funding_spread(
        self,
        perp_quotes: List[PerpFundingQuote],
        notional_usd: float,
        min_net_profit_usd: float,
        regime: MarketRegime,
    ) -> List[ArbitrageOpportunity]:
        """Long Perp on low-funding venue + Short Perp on high-funding venue (Delta-neutral rate spread)."""
        by_sym: Dict[str, List[PerpFundingQuote]] = {}
        for pq in perp_quotes:
            by_sym.setdefault(pq.symbol, []).append(pq)

        results: List[ArbitrageOpportunity] = []
        for sym, list_pq in by_sym.items():
            if len(list_pq) < 2:
                continue
            low_f = min(list_pq, key=lambda x: x.funding_rate_8h)
            high_f = max(list_pq, key=lambda x: x.funding_rate_8h)
            if low_f.venue_id == high_f.venue_id:
                continue
            spread_8h = high_f.funding_rate_8h - low_f.funding_rate_8h
            if spread_8h <= 0.00015:
                continue
            gross_bps = spread_8h * 9.0 * 10_000.0  # 3-day differential
            gross_profit = notional_usd * (gross_bps / 10_000.0)
            fees = notional_usd * (10.0 / 10_000.0) * 2.0
            slip = notional_usd * (2.0 / 10_000.0)
            net = gross_profit - fees - slip
            if net < min_net_profit_usd:
                continue
            roi_bps = (net / notional_usd) * 10_000.0
            legs = [
                ArbLeg(1, f"{low_f.venue_id}_perp", f"{low_f.venue_name} Perp", "CEX", sym, "LONG_PERP",
                       "USDT", sym.split("/")[0], low_f.mark_price, low_f.mark_price * 1.0001, 1.0, 5.0,
                       round(fees / 2, 4), 0.0, None, 400_000.0, 400_000.0, self._perp_trade_url(low_f.venue_id, sym)),
                ArbLeg(2, f"{high_f.venue_id}_perp", f"{high_f.venue_name} Perp", "CEX", sym, "SHORT_PERP",
                       sym.split("/")[0], "USDT", high_f.mark_price, high_f.mark_price * 0.9999, 1.0, 5.0,
                       round(fees / 2, 4), 0.0, None, 400_000.0, 400_000.0, self._perp_trade_url(high_f.venue_id, sym)),
            ]
            profit = ProfitBreakdown(round(notional_usd, 2), round(gross_bps, 2), round(gross_profit, 4), round(fees, 4), round(slip, 4), 0.0, 0.0, round(net, 4), round(roi_bps, 2), round(roi_bps / 100.0, 4))
            win = estimate_window_duration(ArbStrategyType.CROSS_VENUE_FUNDING_SPREAD, legs, gross_bps, self.chains_config)
            score = compute_opportunity_score(profit, win, 400_000.0, ArbStrategyType.CROSS_VENUE_FUNDING_SPREAD, [], regime=regime)
            results.append(
                ArbitrageOpportunity(
                    opportunity_id=f"fspread:{sym}:{low_f.venue_id}->{high_f.venue_id}",
                    strategy_type=ArbStrategyType.CROSS_VENUE_FUNDING_SPREAD,
                    title=f"跨所费率剪刀差 {sym}: 多 {low_f.venue_name}({low_f.funding_rate_8h*100:.3f}%) / 空 {high_f.venue_name}({high_f.funding_rate_8h*100:.3f}%)",
                    path_summary=f"Long Perp {low_f.venue_id} + Short Perp {high_f.venue_id}",
                    legs=legs, profit=profit, window=win, max_executable_usd=400_000.0,
                    opportunity_score=score, market_regime=regime,
                )
            )
        return results

    def _find_cash_and_carry_basis(
        self,
        matrix: MarketMatrix,
        perp_quotes: List[PerpFundingQuote],
        notional_usd: float,
        min_net_profit_usd: float,
        regime: MarketRegime,
    ) -> List[ArbitrageOpportunity]:
        """Buy spot + short delivery/mark premium when basis > 25 bps."""
        results: List[ArbitrageOpportunity] = []
        for pq in perp_quotes:
            spot_list = [q for q in matrix.quotes_by_symbol.get(pq.symbol, []) if q.has_executable_depth("BUY", notional_usd)]
            if not spot_list:
                continue
            best_spot = min(spot_list, key=lambda q: q.ask_price)
            eff_buy, slip_bps = best_spot.effective_buy_price(notional_usd)
            basis_bps = ((pq.mark_price - eff_buy) / eff_buy) * 10_000.0
            if basis_bps < 25.0:
                continue
            gross_profit = notional_usd * (basis_bps / 10_000.0)
            fees = notional_usd * ((best_spot.taker_fee_bps + 5.0) / 10_000.0)
            slip_cost = notional_usd * (slip_bps / 10_000.0)
            net = gross_profit - fees - slip_cost
            if net < min_net_profit_usd:
                continue
            roi_bps = (net / notional_usd) * 10_000.0
            depth = best_spot.available_book_quote("BUY")
            legs = [
                ArbLeg(1, best_spot.venue_id, best_spot.venue_name, "CEX", pq.symbol, "BUY", best_spot.quote_asset, best_spot.base_asset,
                       best_spot.ask_price, eff_buy, round(slip_bps, 2), best_spot.taker_fee_bps, round(fees * 0.6, 4), 0.0, None,
                       best_spot.liquidity_usd, round(depth, 2), best_spot.trade_url),
                ArbLeg(2, f"{pq.venue_id}_fut", f"{pq.venue_name} Basis", "CEX", pq.symbol, "SHORT_PERP", best_spot.base_asset, best_spot.quote_asset,
                       pq.mark_price, pq.mark_price, 1.0, 5.0, round(fees * 0.4, 4), 0.0, None, 500_000.0, 500_000.0, self._perp_trade_url(pq.venue_id, pq.symbol)),
            ]
            profit = ProfitBreakdown(round(notional_usd, 2), round(basis_bps, 2), round(gross_profit, 4), round(fees, 4), round(slip_cost, 4), 0.0, 0.0, round(net, 4), round(roi_bps, 2), round(roi_bps / 100.0, 4))
            win = estimate_window_duration(ArbStrategyType.CASH_AND_CARRY_BASIS, legs, basis_bps, self.chains_config)
            score = compute_opportunity_score(profit, win, min(depth, 500_000.0), ArbStrategyType.CASH_AND_CARRY_BASIS, [], regime=regime)
            results.append(
                ArbitrageOpportunity(
                    opportunity_id=f"basis:{pq.symbol}:{best_spot.venue_id}->{pq.venue_id}",
                    strategy_type=ArbStrategyType.CASH_AND_CARRY_BASIS,
                    title=f"期现基差收敛 {pq.symbol}: 买现货({best_spot.venue_name}) + 空合约({pq.venue_name} +{basis_bps:.1f}bps)",
                    path_summary=f"Spot {best_spot.venue_id} + Short Basis {pq.venue_id}",
                    legs=legs, profit=profit, window=win, max_executable_usd=round(min(depth, 500_000.0), 2),
                    opportunity_score=score, market_regime=regime,
                )
            )
        return results

    def _build_directed_graph(self, matrix: MarketMatrix, notional_usd: float) -> Dict[str, List[_DirectedEdge]]:
        usd_map = {'USDT': 1.0, 'USDC': 1.0, 'USD': 1.0, 'DAI': 1.0}
        for qs in matrix.quotes_by_symbol.values():
            for q0 in qs:
                if q0.quote_asset in ('USDT', 'USDC', 'USD') and q0.mid_price > 0:
                    usd_map.setdefault(q0.base_asset, q0.mid_price)
        adj: Dict[str, List[_DirectedEdge]] = {}
        for quotes in matrix.quotes_by_symbol.values():
            for q in quotes:
                if q.ask_price <= 0 or q.bid_price <= 0:
                    continue
                nq = notional_usd / usd_map.get(q.quote_asset, 1.0)
                if q.has_executable_depth("BUY", notional_usd, notional_quote=nq):
                    adj.setdefault(q.quote_asset, []).append(_DirectedEdge(q.quote_asset, q.base_asset, "BUY", q, 1.0 / q.ask_price, q.taker_fee_bps))
                if q.has_executable_depth("SELL", notional_usd, notional_quote=nq):
                    adj.setdefault(q.base_asset, []).append(_DirectedEdge(q.base_asset, q.quote_asset, "SELL", q, q.bid_price, q.taker_fee_bps))
        return adj

    def _find_triangular_opportunities(
        self,
        matrix: MarketMatrix,
        notional_usd: float,
        min_net_profit_usd: float,
        min_net_roi_bps: float,
        anchor_assets: Tuple[str, ...],
        regime: MarketRegime,
    ) -> List[ArbitrageOpportunity]:
        adj = self._build_directed_graph(matrix, notional_usd)
        results: List[ArbitrageOpportunity] = []
        seen_signatures = set()
        for start_asset in anchor_assets:
            for e1 in adj.get(start_asset, []):
                if e1.to_asset == start_asset:
                    continue
                for e2 in adj.get(e1.to_asset, []):
                    if e2.to_asset in (start_asset, e1.to_asset):
                        continue
                    for e3 in adj.get(e2.to_asset, []):
                        if e3.to_asset != start_asset or e1.rate * e2.rate * e3.rate <= 1.0002:
                            continue
                        sig = f"{start_asset}->{e1.to_asset}->{e2.to_asset}@{e1.quote.venue_id},{e2.quote.venue_id},{e3.quote.venue_id}"
                        if sig in seen_signatures:
                            continue
                        seen_signatures.add(sig)
                        opp = self._evaluate_cycle([e1, e2, e3], start_asset, notional_usd, regime)
                        if opp and opp.profit.net_profit_usd >= min_net_profit_usd and opp.profit.net_roi_bps >= min_net_roi_bps:
                            results.append(opp)
        return results

    def _evaluate_cycle(
        self,
        edges: List[_DirectedEdge],
        start_asset: str,
        notional_usd: float,
        regime: MarketRegime,
    ) -> Optional[ArbitrageOpportunity]:
        current_amount = notional_usd
        raw_amount = notional_usd
        total_fees_usd = 0.0
        total_gas_usd = 0.0
        legs: List[ArbLeg] = []
        venues, chains = set(), set()

        for idx, edge in enumerate(edges, start=1):
            q = edge.quote
            venues.add(q.venue_id)
            if q.chain:
                chains.add(q.chain)
            if edge.side == "BUY":
                if not q.has_executable_depth("BUY", notional_usd, notional_quote=current_amount):
                    return None
                eff_px, slip_bps = q.effective_buy_price(notional_usd, notional_quote=current_amount)
                eff_rate, quoted_px = 1.0 / eff_px, q.ask_price
            else:
                if not q.has_executable_depth("SELL", notional_usd, notional_quote=current_amount * q.bid_price):
                    return None
                eff_px, slip_bps = q.effective_sell_price(notional_usd, notional_quote=current_amount * q.bid_price)
                eff_rate, quoted_px = eff_px, q.bid_price

            raw_amount *= edge.rate
            leg_fee_usd = notional_usd * (edge.fee_bps / 10_000.0)
            total_fees_usd += leg_fee_usd
            total_gas_usd += q.gas_cost_usd
            current_amount = current_amount * eff_rate * (1.0 - edge.fee_bps / 10_000.0)
            depth = q.available_book_quote(edge.side)
            legs.append(
                ArbLeg(idx, q.venue_id, q.venue_name, q.venue_type.value, q.symbol, edge.side, edge.from_asset, edge.to_asset,
                       quoted_px, eff_px, round(slip_bps, 2), edge.fee_bps, round(leg_fee_usd, 4), q.gas_cost_usd,
                       q.chain, q.liquidity_usd, round(depth, 2), q.trade_url)
            )

        gross_profit_usd = raw_amount - notional_usd
        gross_spread_bps = (gross_profit_usd / notional_usd) * 10_000.0
        transfer_cost = 2.0 * (len(venues) - 1) if len(venues) > 1 else 0.0
        net_profit_usd = (current_amount - notional_usd) - total_gas_usd - transfer_cost
        slippage_cost_usd = max(0.0, gross_profit_usd - total_fees_usd - (current_amount - notional_usd))
        net_roi_bps = (net_profit_usd / notional_usd) * 10_000.0

        risk_flags: List[str] = []
        if len(chains) > 1:
            risk_flags.append("CROSS_CHAIN_BRIDGE")
        min_depth = min((l.available_depth_usd for l in legs if l.available_depth_usd > 0), default=100_000.0)
        if min_depth < 100_000:
            risk_flags.append("LOW_LIQUIDITY")

        profit = ProfitBreakdown(
            round(notional_usd, 2), round(gross_spread_bps, 2), round(gross_profit_usd, 4),
            round(total_fees_usd, 4), round(slippage_cost_usd, 4), round(total_gas_usd, 4),
            round(transfer_cost, 4), round(net_profit_usd, 4), round(net_roi_bps, 2), round(net_roi_bps / 100.0, 4),
        )
        window = estimate_window_duration(ArbStrategyType.TRIANGULAR, legs, gross_spread_bps, self.chains_config)
        max_exec_usd = round(min_depth, 2)
        score = compute_opportunity_score(profit, window, max_exec_usd, ArbStrategyType.TRIANGULAR, risk_flags, regime=regime)
        path_str = " -> ".join([start_asset] + [e.to_asset for e in edges])
        venue_str = " / ".join(sorted(venues))

        return ArbitrageOpportunity(
            opportunity_id=f"tri:{path_str}:{venue_str}",
            strategy_type=ArbStrategyType.TRIANGULAR,
            title=f"三角套利 {path_str} ({venue_str})",
            path_summary=path_str,
            legs=legs, profit=profit, window=window, max_executable_usd=max_exec_usd,
            opportunity_score=score, market_regime=regime, risk_flags=risk_flags,
        )

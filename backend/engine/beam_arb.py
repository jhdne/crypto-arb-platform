"""Innovative Arbitrary-Length (2 to 10+ Hops) Multi-Market Arbitrage Discovery Algorithm.

Combines:
1. Cross-venue price dispersion scoring to focus search beams on misaligned tokens.
2. Negative-log multiplicative rate transformation across CEX Spot, Futures/Perp, DEX, DeFi & Bridges.
3. Pruned Beam Search up to `max_hops` (default 10) to avoid O(V^10) explosion while
   finding the highest-net-profit multi-hop paths across thousands of tokens.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Dict, List, Optional, Tuple

from backend.engine.evaluator import compute_opportunity_score, estimate_window_duration
from backend.models.arbitrage import (
    ArbLeg,
    ArbStrategyType,
    ArbitrageOpportunity,
    MarketRegime,
    ProfitBreakdown,
)
from backend.models.market import MarketMatrix, NormalizedQuote, VenueType


@dataclass
class GraphEdge:
    from_asset: str
    to_asset: str
    side: str                  # "BUY", "SELL", "BRIDGE", "YIELD_SWAP"
    quote: NormalizedQuote
    net_rate_est: float        # Estimated output/input ratio after fee & gas approx
    raw_rate: float


@dataclass
class _BeamState:
    current_asset: str
    cum_mult: float
    edges: List[GraphEdge]
    visited_assets: Tuple[str, ...]


class AdaptiveBeamArbitrageFinder:
    """Discovers optimal 2-to-10-hop arbitrage cycles across CEX, DEX, DeFi, Futures & Bridges."""

    def __init__(self, config: Dict[str, Any]) -> None:
        self.config = config
        self.chains_config = config.get("chains", {})

    def _compute_token_dispersion(self, matrix: MarketMatrix) -> Dict[str, float]:
        """Score each token by cross-venue price dispersion (bps) to prioritize misaligned tokens."""
        by_base: Dict[str, List[float]] = {}
        for quotes in matrix.quotes_by_symbol.values():
            for q in quotes:
                if q.quote_asset in ("USDT", "USDC", "USD") and q.mid_price > 0:
                    by_base.setdefault(q.base_asset, []).append(q.mid_price)
        scores: Dict[str, float] = {}
        for base, prices in by_base.items():
            if len(prices) >= 2:
                lo, hi = min(prices), max(prices)
                scores[base] = ((hi - lo) / lo) * 10_000.0
            else:
                scores[base] = 5.0
        return scores

    def build_multimarket_graph(
        self,
        matrix: MarketMatrix,
        notional_usd: float,
    ) -> Dict[str, List[GraphEdge]]:
        adj: Dict[str, List[GraphEdge]] = {}
        for quotes in matrix.quotes_by_symbol.values():
            for q in quotes:
                if q.ask_price <= 0 or q.bid_price <= 0:
                    continue
                fee_mult = 1.0 - (q.taker_fee_bps / 10_000.0)
                gas_pen = min(0.02, q.gas_cost_usd / max(100.0, notional_usd))

                # quote_asset -> base_asset (BUY)
                buy_net = (1.0 / q.ask_price) * fee_mult * (1.0 - gas_pen)
                adj.setdefault(q.quote_asset, []).append(
                    GraphEdge(q.quote_asset, q.base_asset, "BUY", q, buy_net, 1.0 / q.ask_price)
                )
                # base_asset -> quote_asset (SELL)
                sell_net = q.bid_price * fee_mult * (1.0 - gas_pen)
                adj.setdefault(q.base_asset, []).append(
                    GraphEdge(q.base_asset, q.quote_asset, "SELL", q, sell_net, q.bid_price)
                )

        # Sort outgoing edges per node by asset dispersion + liquidity to guide beam expansion
        disp = self._compute_token_dispersion(matrix)
        for asset, edges in adj.items():
            edges.sort(
                key=lambda e: (disp.get(e.to_asset, 0.0) + math.log10(max(1000.0, e.quote.liquidity_usd))),
                reverse=True,
            )
            # Cap fanout per node to top 24 edges for bounded latency on 1000+ token graphs
            adj[asset] = edges[:48]
        return adj

    def find_multihop_cycles(
        self,
        matrix: MarketMatrix,
        notional_usd: float = 10_000.0,
        min_hops: int = 2,
        max_hops: int = 10,
        beam_width: int = 35,
        min_net_profit_usd: float = 1.0,
        anchors: Tuple[str, ...] = ("USDT", "USDC", "USD", "ETH", "BTC", "SOL"),
        regime: MarketRegime = MarketRegime.CALM,
    ) -> List[ArbitrageOpportunity]:
        adj = self.build_multimarket_graph(matrix, notional_usd)
        discovered: List[ArbitrageOpportunity] = []
        seen_sigs = set()

        for start_asset in anchors:
            if start_asset not in adj:
                continue
            beam: List[_BeamState] = [_BeamState(start_asset, 1.0, [], (start_asset,))]

            for hop in range(1, max_hops + 1):
                next_beam: List[_BeamState] = []
                for state in beam:
                    for edge in adj.get(state.current_asset, []):
                        # Avoid trivial immediate 1-step reversal on the same venue
                        if state.edges and edge.quote.venue_id == state.edges[-1].quote.venue_id and edge.to_asset == state.edges[-1].from_asset:
                            continue

                        new_mult = state.cum_mult * edge.net_rate_est
                        # Prune hopeless paths early
                        if new_mult < 0.94:
                            continue

                        if edge.to_asset == start_asset:
                            if hop >= min_hops and new_mult > 1.0005:
                                sig = f"{hop}h:" + "->".join(
                                    f"{e.from_asset}@{e.quote.venue_id}" for e in (state.edges + [edge])
                                )
                                if sig not in seen_sigs:
                                    seen_sigs.add(sig)
                                    opp = self._evaluate_multihop_cycle(
                                        state.edges + [edge], start_asset, notional_usd, regime
                                    )
                                    if opp and opp.profit.net_profit_usd >= min_net_profit_usd:
                                        discovered.append(opp)
                            continue

                        # Allow revisiting intermediate assets only if via a different venue, up to max_hops
                        if edge.to_asset in state.visited_assets[1:]:
                            continue

                        next_beam.append(
                            _BeamState(
                                current_asset=edge.to_asset,
                                cum_mult=new_mult,
                                edges=state.edges + [edge],
                                visited_assets=state.visited_assets + (edge.to_asset,),
                            )
                        )

                if not next_beam:
                    break
                # Keep top `beam_width` states by cumulative multiplicative return
                next_beam.sort(key=lambda s: s.cum_mult, reverse=True)
                beam = next_beam[:beam_width]

        discovered.sort(key=lambda o: (o.opportunity_score, o.profit.net_profit_usd), reverse=True)
        return discovered

    def _evaluate_multihop_cycle(
        self,
        edges: List[GraphEdge],
        start_asset: str,
        notional_usd: float,
        regime: MarketRegime,
    ) -> Optional[ArbitrageOpportunity]:
        current_amt = notional_usd
        raw_amt = notional_usd
        total_fees_usd = 0.0
        total_gas_usd = 0.0
        legs: List[ArbLeg] = []
        venues = set()
        chains = set()
        venue_types = set()

        for idx, edge in enumerate(edges, start=1):
            q = edge.quote
            venues.add(q.venue_id)
            venue_types.add(q.venue_type.value)
            if q.chain:
                chains.add(q.chain)

            if edge.side == "BUY":
                eff_px, slip_bps = q.effective_buy_price(notional_usd, notional_quote=current_amt if edge.from_asset in ("USDT", "USDC", "USD") else notional_usd)
                eff_rate, quoted_px = 1.0 / eff_px, q.ask_price
            else:
                eff_px, slip_bps = q.effective_sell_price(notional_usd, notional_quote=current_amt * q.bid_price if edge.to_asset in ("USDT", "USDC", "USD") else notional_usd)
                eff_rate, quoted_px = eff_px, q.bid_price

            raw_amt *= edge.raw_rate
            leg_fee_usd = notional_usd * (q.taker_fee_bps / 10_000.0)
            total_fees_usd += leg_fee_usd
            total_gas_usd += q.gas_cost_usd
            current_amt = current_amt * eff_rate * (1.0 - q.taker_fee_bps / 10_000.0)

            legs.append(
                ArbLeg(
                    idx, q.venue_id, q.venue_name, q.venue_type.value, q.symbol, edge.side,
                    edge.from_asset, edge.to_asset, quoted_px, eff_px, round(slip_bps, 2),
                    q.taker_fee_bps, round(leg_fee_usd, 4), q.gas_cost_usd, q.chain, q.liquidity_usd,
                )
            )

        # Normalize start_asset if non-USD anchor (approx via first leg USD equivalent)
        gross_profit_usd = raw_amt - notional_usd
        gross_spread_bps = (gross_profit_usd / notional_usd) * 10_000.0
        cross_venue_hops = sum(1 for i in range(1, len(edges)) if edges[i].quote.venue_id != edges[i - 1].quote.venue_id)
        transfer_cost = 1.2 * cross_venue_hops
        net_profit_usd = (current_amt - notional_usd) - total_gas_usd - transfer_cost
        slippage_cost_usd = max(0.0, gross_profit_usd - total_fees_usd - (current_amt - notional_usd))
        net_roi_bps = (net_profit_usd / notional_usd) * 10_000.0

        hops = len(edges)
        if hops == 2:
            if venue_types == {"CEX"}:
                strategy = ArbStrategyType.CEX_CEX
            elif venue_types == {"DEX"}:
                strategy = ArbStrategyType.DEX_DEX
            else:
                strategy = ArbStrategyType.CEX_DEX
        else:
            strategy = ArbStrategyType.TRIANGULAR

        risk_flags: List[str] = []
        if len(chains) > 1:
            risk_flags.append("CROSS_CHAIN_BRIDGE")
        if hops >= 5:
            risk_flags.append(f"MULTI_HOP_{hops}")

        min_liq = min((l.liquidity_usd for l in legs if l.liquidity_usd > 0), default=100_000.0)
        profit = ProfitBreakdown(
            round(notional_usd, 2), round(gross_spread_bps, 2), round(gross_profit_usd, 4),
            round(total_fees_usd, 4), round(slippage_cost_usd, 4), round(total_gas_usd, 4),
            round(transfer_cost, 4), round(net_profit_usd, 4), round(net_roi_bps, 2), round(net_roi_bps / 100.0, 4),
        )
        window = estimate_window_duration(strategy, legs, gross_spread_bps, self.chains_config)
        max_exec_usd = round(max(notional_usd, min_liq * 0.12), 2)
        score = compute_opportunity_score(profit, window, max_exec_usd, strategy, risk_flags, regime=regime)

        path_tokens = [start_asset] + [e.to_asset for e in edges]
        path_str = " → ".join(path_tokens)
        venue_str = " → ".join(dict.fromkeys(e.quote.venue_name for e in edges))

        return ArbitrageOpportunity(
            opportunity_id=f"beam:{hops}h:{path_str}:{venue_str}",
            strategy_type=strategy,
            title=f"[{hops}跳] {path_str} ({venue_str})",
            path_summary=path_str,
            legs=legs,
            profit=profit,
            window=window,
            max_executable_usd=max_exec_usd,
            opportunity_score=score,
            market_regime=regime,
            risk_flags=risk_flags,
        )

"""Innovative Arbitrary-Length (2 to 10+ Hops) Multi-Market Arbitrage Discovery Algorithm.

Combines:
1. Strict Executable-Depth Filtering (rejects any leg lacking 100% L2/AMM depth).
2. Cross-venue price dispersion scoring + SPFA Negative-Cycle Detection on -ln(rate).
3. Pruned Beam Search up to `max_hops` (default 10) across CEX, DEX, DeFi, Futures & Bridges.
"""
from __future__ import annotations

from collections import deque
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
from backend.models.market import MarketMatrix, NormalizedQuote


@dataclass
class GraphEdge:
    from_asset: str
    to_asset: str
    side: str
    quote: NormalizedQuote
    net_rate_est: float
    raw_rate: float


@dataclass
class _BeamState:
    current_asset: str
    cum_mult: float
    edges: List[GraphEdge]
    visited_assets: Tuple[str, ...]


class AdaptiveBeamArbitrageFinder:
    """Discovers optimal 2-to-10-hop arbitrage cycles with strict depth validation & SPFA."""

    def __init__(self, config: Dict[str, Any]) -> None:
        self.config = config
        self.chains_config = config.get("chains", {})

    def _compute_token_dispersion(self, matrix: MarketMatrix) -> Dict[str, float]:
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
        usd_map = {'USDT': 1.0, 'USDC': 1.0, 'USD': 1.0, 'DAI': 1.0}
        for qs in matrix.quotes_by_symbol.values():
            for q0 in qs:
                if q0.quote_asset in ('USDT', 'USDC', 'USD') and q0.mid_price > 0:
                    usd_map.setdefault(q0.base_asset, q0.mid_price)
        for _ in range(3):
            for qs in matrix.quotes_by_symbol.values():
                for q0 in qs:
                    if q0.quote_asset in usd_map and q0.base_asset not in usd_map and q0.mid_price > 0:
                        usd_map[q0.base_asset] = q0.mid_price * usd_map[q0.quote_asset]
        adj: Dict[str, List[GraphEdge]] = {}
        for quotes in matrix.quotes_by_symbol.values():
            for q in quotes:
                if q.ask_price <= 0 or q.bid_price <= 0:
                    continue
                fee_mult = 1.0 - (q.taker_fee_bps / 10_000.0)
                gas_pen = min(0.02, q.gas_cost_usd / max(100.0, notional_usd))

                nq = notional_usd / usd_map.get(q.quote_asset, 1.0)
                if q.has_executable_depth("BUY", notional_usd, notional_quote=nq):
                    eff_buy, _ = q.effective_buy_price(notional_usd, notional_quote=nq)
                    buy_net = (1.0 / eff_buy) * fee_mult * (1.0 - gas_pen)
                    adj.setdefault(q.quote_asset, []).append(
                        GraphEdge(q.quote_asset, q.base_asset, "BUY", q, buy_net, 1.0 / q.ask_price)
                    )
                if q.has_executable_depth("SELL", notional_usd, notional_quote=nq):
                    eff_sell, _ = q.effective_sell_price(notional_usd, notional_quote=nq)
                    sell_net = eff_sell * fee_mult * (1.0 - gas_pen)
                    adj.setdefault(q.base_asset, []).append(
                        GraphEdge(q.base_asset, q.quote_asset, "SELL", q, sell_net, q.bid_price)
                    )

        disp = self._compute_token_dispersion(matrix)
        for asset, edges in adj.items():
            edges.sort(
                key=lambda e: (disp.get(e.to_asset, 0.0) + math.log10(max(1000.0, e.quote.liquidity_usd))),
                reverse=True,
            )
            adj[asset] = edges[:48]
        return adj

    def find_spfa_negative_cycles(
        self,
        adj: Dict[str, List[GraphEdge]],
        start_asset: str = "USDT",
        max_hops: int = 10,
    ) -> List[List[GraphEdge]]:
        """SPFA negative-cycle detector on -ln(net_rate_est) to uncover hidden multi-hop cycles."""
        if start_asset not in adj:
            return []
        dist: Dict[str, float] = {start_asset: 0.0}
        parent_edge: Dict[str, GraphEdge] = {}
        in_queue = {start_asset}
        relax_count: Dict[str, int] = {start_asset: 0}
        queue = deque([start_asset])
        found_cycles: List[List[GraphEdge]] = []

        while queue and len(found_cycles) < 5:
            u = queue.popleft()
            in_queue.discard(u)
            for edge in adj.get(u, []):
                if edge.net_rate_est <= 0:
                    continue
                w = -math.log(edge.net_rate_est)
                nd = dist[u] + w
                v = edge.to_asset
                if nd < dist.get(v, float("inf")) - 1e-6:
                    dist[v] = nd
                    parent_edge[v] = edge
                    relax_count[v] = relax_count.get(u, 0) + 1
                    if relax_count[v] > max_hops + 2:
                        # Trace back negative cycle
                        curr = v
                        for _ in range(max_hops):
                            if curr in parent_edge:
                                curr = parent_edge[curr].from_asset
                        cycle: List[GraphEdge] = []
                        seen_nodes = set()
                        node = curr
                        while node not in seen_nodes and node in parent_edge and len(cycle) < max_hops:
                            seen_nodes.add(node)
                            pe = parent_edge[node]
                            cycle.append(pe)
                            node = pe.from_asset
                        if len(cycle) >= 2 and cycle[-1].from_asset == cycle[0].to_asset:
                            cycle.reverse()
                            found_cycles.append(cycle)
                        break
                    if v not in in_queue:
                        queue.append(v)
                        in_queue.add(v)
        return found_cycles

    def find_multihop_cycles(
        self,
        matrix: MarketMatrix,
        notional_usd: float = 10_000.0,
        min_hops: int = 2,
        max_hops: int = 10,
        beam_width: int = 40,
        min_net_profit_usd: float = 1.0,
        anchors: Tuple[str, ...] = ("USDT", "USDC", "USD", "ETH", "BTC", "SOL"),
        regime: MarketRegime = MarketRegime.CALM,
    ) -> List[ArbitrageOpportunity]:
        adj = self.build_multimarket_graph(matrix, notional_usd)
        discovered: List[ArbitrageOpportunity] = []
        seen_sigs = set()

        # 1. SPFA negative-cycle pass
        for anchor in anchors[:3]:
            for cycle_edges in self.find_spfa_negative_cycles(adj, anchor, max_hops=max_hops):
                sig = f"spfa:{len(cycle_edges)}h:" + "->".join(f"{e.from_asset}@{e.quote.venue_id}" for e in cycle_edges)
                if sig not in seen_sigs:
                    seen_sigs.add(sig)
                    opp = self._evaluate_multihop_cycle(cycle_edges, cycle_edges[0].from_asset, notional_usd, regime)
                    if opp and opp.profit.net_profit_usd >= min_net_profit_usd:
                        discovered.append(opp)

        # 2. Dispersion-Guided Beam Search pass (2 to max_hops)
        for start_asset in anchors:
            if start_asset not in adj:
                continue
            beam: List[_BeamState] = [_BeamState(start_asset, 1.0, [], (start_asset,))]

            for hop in range(1, max_hops + 1):
                next_beam: List[_BeamState] = []
                for state in beam:
                    for edge in adj.get(state.current_asset, []):
                        if state.edges and edge.quote.venue_id == state.edges[-1].quote.venue_id and edge.to_asset == state.edges[-1].from_asset:
                            continue

                        new_mult = state.cum_mult * edge.net_rate_est
                        if new_mult < 0.94:
                            continue

                        if edge.to_asset == start_asset:
                            if hop >= min_hops and new_mult > 1.0005:
                                sig = f"{hop}h:" + "->".join(f"{e.from_asset}@{e.quote.venue_id}" for e in (state.edges + [edge]))
                                if sig not in seen_sigs:
                                    seen_sigs.add(sig)
                                    opp = self._evaluate_multihop_cycle(state.edges + [edge], start_asset, notional_usd, regime)
                                    if opp and opp.profit.net_profit_usd >= min_net_profit_usd:
                                        discovered.append(opp)
                            continue

                        if edge.to_asset in state.visited_assets[1:]:
                            continue

                        next_beam.append(_BeamState(edge.to_asset, new_mult, state.edges + [edge], state.visited_assets + (edge.to_asset,)))

                if not next_beam:
                    break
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
        venues, chains, venue_types = set(), set(), set()

        for idx, edge in enumerate(edges, start=1):
            q = edge.quote
            venues.add(q.venue_id)
            venue_types.add(q.venue_type.value)
            if q.chain:
                chains.add(q.chain)

            if edge.side == "BUY":
                nq = current_amt
                if not q.has_executable_depth("BUY", notional_usd, notional_quote=nq):
                    return None
                eff_px, slip_bps = q.effective_buy_price(notional_usd, notional_quote=nq)
                eff_rate, quoted_px = 1.0 / eff_px, q.ask_price
            else:
                nq = current_amt * q.bid_price
                if not q.has_executable_depth("SELL", notional_usd, notional_quote=nq):
                    return None
                eff_px, slip_bps = q.effective_sell_price(notional_usd, notional_quote=nq)
                eff_rate, quoted_px = eff_px, q.bid_price

            raw_amt *= edge.raw_rate
            leg_fee_usd = notional_usd * (q.taker_fee_bps / 10_000.0)
            total_fees_usd += leg_fee_usd
            total_gas_usd += q.gas_cost_usd
            current_amt = current_amt * eff_rate * (1.0 - q.taker_fee_bps / 10_000.0)
            depth = q.available_book_quote(edge.side)

            legs.append(
                ArbLeg(
                    idx, q.venue_id, q.venue_name, q.venue_type.value, q.symbol, edge.side,
                    edge.from_asset, edge.to_asset, quoted_px, eff_px, round(slip_bps, 2),
                    q.taker_fee_bps, round(leg_fee_usd, 4), q.gas_cost_usd, q.chain,
                    q.liquidity_usd, round(depth, 2), q.trade_url,
                )
            )

        gross_profit_usd = raw_amt - notional_usd
        gross_spread_bps = (gross_profit_usd / notional_usd) * 10_000.0
        cross_venue_hops = sum(1 for i in range(1, len(edges)) if edges[i].quote.venue_id != edges[i - 1].quote.venue_id)
        transfer_cost = 1.2 * cross_venue_hops
        net_profit_usd = (current_amt - notional_usd) - total_gas_usd - transfer_cost
        slippage_cost_usd = max(0.0, gross_profit_usd - total_fees_usd - (current_amt - notional_usd))
        net_roi_bps = (net_profit_usd / notional_usd) * 10_000.0

        hops = len(edges)
        if hops == 2:
            strategy = ArbStrategyType.CEX_CEX if venue_types == {"CEX"} else (ArbStrategyType.DEX_DEX if venue_types == {"DEX"} else ArbStrategyType.CEX_DEX)
        else:
            strategy = ArbStrategyType.TRIANGULAR

        risk_flags: List[str] = []
        if len(chains) > 1:
            risk_flags.append("CROSS_CHAIN_BRIDGE")
        if hops >= 5:
            risk_flags.append(f"MULTI_HOP_{hops}")

        min_depth = min((l.available_depth_usd for l in legs if l.available_depth_usd > 0), default=100_000.0)
        profit = ProfitBreakdown(
            round(notional_usd, 2), round(gross_spread_bps, 2), round(gross_profit_usd, 4),
            round(total_fees_usd, 4), round(slippage_cost_usd, 4), round(total_gas_usd, 4),
            round(transfer_cost, 4), round(net_profit_usd, 4), round(net_roi_bps, 2), round(net_roi_bps / 100.0, 4),
        )
        window = estimate_window_duration(strategy, legs, gross_spread_bps, self.chains_config)
        max_exec_usd = round(min_depth, 2)
        score = compute_opportunity_score(profit, window, max_exec_usd, strategy, risk_flags, regime=regime)

        path_tokens = [start_asset] + [e.to_asset for e in edges]
        path_str = " → ".join(path_tokens)
        venue_str = " → ".join(dict.fromkeys(e.quote.venue_name for e in edges))

        return ArbitrageOpportunity(
            opportunity_id=f"beam:{hops}h:{path_str}:{venue_str}",
            strategy_type=strategy,
            title=f"[{hops}跳] {path_str} ({venue_str})",
            path_summary=path_str,
            legs=legs, profit=profit, window=window, max_executable_usd=max_exec_usd,
            opportunity_score=score, market_regime=regime, risk_flags=risk_flags,
        )

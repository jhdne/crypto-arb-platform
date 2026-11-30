"""Tests for Adaptive Dispersion-Guided Beam Search (up to 10 hops) & rotating multi-market universe."""
from __future__ import annotations

import time
import unittest

from backend.engine.beam_arb import AdaptiveBeamArbitrageFinder
from backend.engine.live_universe import build_dynamic_multimarket_snapshot
from backend.engine.normalizer import load_sources_config
from backend.models.market import MarketMatrix, NormalizedQuote, OrderBookLevel, VenueType
from backend.server import run_scan_payload


class TestMultiHopBeamSearch(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = load_sources_config()
        self.finder = AdaptiveBeamArbitrageFinder(self.cfg)

    def test_five_hop_and_up_to_ten_hop_cross_market_cycle(self) -> None:
        """Construct a 5-hop cross-CEX/DEX/DeFi/Bridge cycle: USDT -> BTC -> ETH -> ARB -> PENDLE -> USDT."""
        now_ms = int(time.time() * 1000)
        m = MarketMatrix(captured_at_ms=now_ms)
        # Leg 1: USDT -> BTC on Binance
        m.add_quote(NormalizedQuote("binance", "Binance", VenueType.CEX, "BTC/USDT", "BTC", "USDT", 94990, 95000,
                                    asks=[OrderBookLevel(95000, 5)], taker_fee_bps=5.0, liquidity_usd=500_000, timestamp_ms=now_ms))
        # Leg 2: BTC -> ETH on OKX
        m.add_quote(NormalizedQuote("okx", "OKX", VenueType.CEX, "ETH/BTC", "ETH", "BTC", 0.035, 0.0351,
                                    asks=[OrderBookLevel(0.0351, 100)], taker_fee_bps=5.0, liquidity_usd=500_000, timestamp_ms=now_ms))
        # Leg 3: ETH -> ARB on Uniswap(Arb)
        m.add_quote(NormalizedQuote("uniswap@arbitrum", "Uniswap (Arb)", VenueType.DEX, "ARB/ETH", "ARB", "ETH", 0.0003, 0.0003,
                                    taker_fee_bps=5.0, chain="arbitrum", gas_cost_usd=0.05, liquidity_usd=2_000_000, timestamp_ms=now_ms))
        # Leg 4: ARB -> PENDLE on Pendle(Arb)
        m.add_quote(NormalizedQuote("pendle@arbitrum", "Pendle (Arb)", VenueType.DEX, "PENDLE/ARB", "PENDLE", "ARB", 5.0, 5.0,
                                    taker_fee_bps=5.0, chain="arbitrum", gas_cost_usd=0.05, liquidity_usd=1_500_000, timestamp_ms=now_ms))
        # Leg 5: PENDLE -> USDT on Gate.io (with 4% positive cycle yield)
        m.add_quote(NormalizedQuote("gateio", "Gate.io", VenueType.CEX, "PENDLE/USDT", "PENDLE", "USDT", 4.25, 4.26,
                                    bids=[OrderBookLevel(4.25, 50_000)], taker_fee_bps=5.0, liquidity_usd=500_000, timestamp_ms=now_ms))

        opps = self.finder.find_multihop_cycles(m, notional_usd=10_000.0, min_hops=4, max_hops=10, min_net_profit_usd=10.0)
        five_hop = [o for o in opps if len(o.legs) == 5]
        self.assertGreaterEqual(len(five_hop), 1)
        self.assertGreater(five_hop[0].profit.net_profit_usd, 100.0)
        self.assertIn("5跳", five_hop[0].title)

    def test_dynamic_24_token_universe_discovers_varied_multihop_paths(self) -> None:
        matrix, _ = build_dynamic_multimarket_snapshot(self.cfg, seed_bucket_sec=1)
        self.assertGreaterEqual(len(matrix.all_symbols()), 24)
        payload = run_scan_payload(notional_usd=10_000.0, min_profit_usd=5.0, max_hops=10, live=False)
        self.assertGreater(payload["opportunities_count"], 3)
        max_len = max(len(o["legs"]) for o in payload["opportunities"])
        self.assertGreaterEqual(max_len, 3)


if __name__ == "__main__":
    unittest.main()

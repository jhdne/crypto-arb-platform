"""Phase 8 tests: strict zero-depth rejection, VWAP vs quoted price, trade_url links, SPFA & new strategies."""
from __future__ import annotations

import time
import unittest

from backend.engine.arbitrage_finder import ArbitrageDiscoveryEngine, PerpFundingQuote
from backend.engine.beam_arb import AdaptiveBeamArbitrageFinder
from backend.engine.evaluator import evaluate_two_leg_arbitrage
from backend.engine.live_universe import build_trade_url
from backend.engine.normalizer import load_sources_config
from backend.models.arbitrage import ArbStrategyType
from backend.models.market import MarketMatrix, NormalizedQuote, OrderBookLevel, VenueType


class TestDepthLinksAndNewStrategies(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = load_sources_config()
        self.now_ms = int(time.time() * 1000)

    def test_zero_or_insufficient_depth_is_rejected(self) -> None:
        # CEX quote with empty orderbook (no depth!) must be rejected
        q_no_depth = NormalizedQuote("binance", "Binance", VenueType.CEX, "BTC/USDT", "BTC", "USDT", 94990, 95000, timestamp_ms=self.now_ms)
        q_ok = NormalizedQuote("okx", "OKX", VenueType.CEX, "BTC/USDT", "BTC", "USDT", 96000, 96010,
                               bids=[OrderBookLevel(96000, 2.0)], asks=[OrderBookLevel(96010, 2.0)], timestamp_ms=self.now_ms)
        self.assertIsNone(evaluate_two_leg_arbitrage("test:nod", q_no_depth, q_ok, 10_000.0, self.cfg["chains"]))

        # CEX quote with only $2,000 depth cannot fill $10,000 notional -> rejected
        q_shallow = NormalizedQuote("binance", "Binance", VenueType.CEX, "BTC/USDT", "BTC", "USDT", 94990, 95000,
                                    asks=[OrderBookLevel(95000, 0.02)], timestamp_ms=self.now_ms)
        self.assertIsNone(evaluate_two_leg_arbitrage("test:shallow", q_shallow, q_ok, 10_000.0, self.cfg["chains"]))

    def test_vwap_differs_from_quoted_and_trade_urls_attached(self) -> None:
        buy_q = NormalizedQuote(
            "binance", "Binance", VenueType.CEX, "ETH/USDT", "ETH", "USDT", 3400, 3401,
            asks=[OrderBookLevel(3401, 1.0), OrderBookLevel(3410, 5.0)],
            taker_fee_bps=10.0, liquidity_usd=100_000.0, timestamp_ms=self.now_ms,
            trade_url=build_trade_url("binance", "ETH", "USDT"),
        )
        sell_q = NormalizedQuote(
            "okx", "OKX", VenueType.CEX, "ETH/USDT", "ETH", "USDT", 3460, 3462,
            bids=[OrderBookLevel(3460, 1.0), OrderBookLevel(3452, 5.0)],
            taker_fee_bps=10.0, liquidity_usd=100_000.0, timestamp_ms=self.now_ms,
            trade_url=build_trade_url("okx", "ETH", "USDT"),
        )
        opp = evaluate_two_leg_arbitrage("test:vwap", buy_q, sell_q, 10_000.0, self.cfg["chains"])
        self.assertIsNotNone(opp)
        self.assertGreater(opp.legs[0].effective_price, opp.legs[0].quoted_price)
        self.assertLess(opp.legs[1].effective_price, opp.legs[1].quoted_price)
        self.assertGreater(opp.legs[0].available_depth_usd, 10_000.0)
        self.assertTrue(opp.legs[0].trade_url.startswith("https://www.binance.com/"))
        self.assertTrue(opp.legs[1].trade_url.startswith("https://www.okx.com/"))

    def test_cross_venue_funding_spread_and_cash_carry(self) -> None:
        m = MarketMatrix(captured_at_ms=self.now_ms)
        m.add_quote(NormalizedQuote("binance", "Binance", VenueType.CEX, "ETH/USDT", "ETH", "USDT", 3400, 3401,
                                    asks=[OrderBookLevel(3401, 20.0)], bids=[OrderBookLevel(3400, 20.0)],
                                    taker_fee_bps=10.0, liquidity_usd=130_000.0, timestamp_ms=self.now_ms,
                                    trade_url=build_trade_url("binance", "ETH", "USDT")))
        perps = [
            PerpFundingQuote("binance", "Binance", "ETH/USDT", mark_price=3405.0, funding_rate_8h=0.0001),
            PerpFundingQuote("hyperliquid", "Hyperliquid", "ETH/USDT", mark_price=3420.0, funding_rate_8h=0.0008),
        ]
        finder = ArbitrageDiscoveryEngine(self.cfg)
        opps = finder.discover_all(m, notional_usd=10_000.0, perp_quotes=perps, include_triangular=False)
        strategies = {o.strategy_type for o in opps}
        self.assertIn(ArbStrategyType.CROSS_VENUE_FUNDING_SPREAD, strategies)
        self.assertIn(ArbStrategyType.CASH_AND_CARRY_BASIS, strategies)


if __name__ == "__main__":
    unittest.main()

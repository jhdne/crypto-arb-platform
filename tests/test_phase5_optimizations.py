"""Tests for expanded 16-channel sources, API key handling, 6 arbitrage strategies, and market regime optimization."""
from __future__ import annotations

import time
import unittest

from backend.connectors.cex_connectors import BitgetConnector, GateIOConnector, KuCoinConnector
from backend.connectors.dex_connectors import BirdeyeConnector, OneInchConnector, PythOracleConnector, ZeroXConnector
from backend.engine.arbitrage_finder import ArbitrageDiscoveryEngine, PerpFundingQuote
from backend.engine.normalizer import load_sources_config
from backend.models.arbitrage import ArbStrategyType, MarketRegime
from backend.models.market import MarketMatrix, NormalizedQuote, OrderBookLevel, VenueType


class TestExpandedSourcesAndStrategies(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = load_sources_config()
        self.now_ms = int(time.time() * 1000)

    def test_16_channels_and_api_key_handling(self) -> None:
        self.assertEqual(len(self.cfg["cex_sources"]), 8)
        self.assertEqual(len(self.cfg["dex_sources"]), 8)

        gate = GateIOConnector("gateio", self.cfg["cex_sources"]["gateio"])
        self.assertEqual(gate.parse_tickers([{"currency_pair": "BTC_USDT", "highest_bid": "95000", "lowest_ask": "95010"}], self.now_ms)[0].venue_id, "gateio")

        kucoin = KuCoinConnector("kucoin", self.cfg["cex_sources"]["kucoin"])
        self.assertEqual(kucoin.parse_all_tickers({"data": {"time": self.now_ms, "ticker": [{"symbol": "ETH-USDT", "buy": "3400", "sell": "3402"}]}}, self.now_ms)[0].venue_id, "kucoin")

        bitget = BitgetConnector("bitget", self.cfg["cex_sources"]["bitget"])
        self.assertEqual(bitget.parse_tickers({"data": [{"symbol": "SOLUSDT", "bidPr": "210", "askPr": "211"}]}, self.now_ms)[0].venue_id, "bitget")

        # Keyed connectors cleanly report missing key when unset, and parse when key is provided
        oneinch = OneInchConnector("oneinch", self.cfg["dex_sources"]["oneinch"], self.cfg["chains"])
        _, h = oneinch.fetch_quotes()
        self.assertFalse(h.healthy)
        self.assertIn("ONEINCH_API_KEY", h.error_message or "")

        oneinch_keyed = OneInchConnector("oneinch", self.cfg["dex_sources"]["oneinch"], self.cfg["chains"], api_key="demo-key")
        _, h_ok = oneinch_keyed.fetch_quotes()
        self.assertTrue(h_ok.healthy)
        self.assertIsNotNone(oneinch_keyed.parse_quote({"dstAmount": "3450000000"}, "ETH", "USDC", "arbitrum", 1.0, 6, self.now_ms))

        zx = ZeroXConnector("zerox", self.cfg["dex_sources"]["zerox"], self.cfg["chains"], api_key="demo-0x")
        self.assertIsNotNone(zx.parse_quote({"buyAmount": "3440000000"}, "ETH", "USDC", "ethereum", 1.0, 6, self.now_ms))

        be = BirdeyeConnector("birdeye", self.cfg["dex_sources"]["birdeye"], self.cfg["chains"], api_key="demo-be")
        self.assertIsNotNone(be.parse_market_data({"data": {"price": 215.0, "liquidity": 500000}}, "SOL", "solana", self.now_ms))

        pyth = PythOracleConnector("pyth", self.cfg["dex_sources"]["pyth"], api_key="demo-pyth")
        prices = pyth.parse_hermes_latest({"parsed": [{"id": "feed1", "price": {"price": "9500000000000", "expo": -8}}]}, {"feed1": "BTC/USD"})
        self.assertAlmostEqual(prices["BTC/USD"], 95000.0)

    def test_stablecoin_peg_spot_perp_and_regime(self) -> None:
        m = MarketMatrix(captured_at_ms=self.now_ms)
        m.add_quote(NormalizedQuote("binance", "Binance", VenueType.CEX, "BTC/USDT", "BTC", "USDT", 95000.0, 95010.0,
                                    bids=[OrderBookLevel(95000.0, 2.0)], asks=[OrderBookLevel(95010.0, 2.0)], taker_fee_bps=10.0, liquidity_usd=500_000.0, timestamp_ms=self.now_ms))
        m.add_quote(NormalizedQuote("gateio", "Gate.io", VenueType.CEX, "BTC/USDC", "BTC", "USDC", 95600.0, 95610.0,
                                    bids=[OrderBookLevel(95600.0, 2.0)], asks=[OrderBookLevel(95610.0, 2.0)], taker_fee_bps=10.0, liquidity_usd=500_000.0, timestamp_ms=self.now_ms))

        finder = ArbitrageDiscoveryEngine(self.cfg)
        self.assertEqual(finder.detect_market_regime(m), MarketRegime.CALM)
        opps = finder.discover_all(m, notional_usd=10_000.0, perp_quotes=[PerpFundingQuote("binance", "Binance", "BTC/USDT", 95250.0, 0.0005)])
        strategies = {o.strategy_type for o in opps}
        self.assertIn(ArbStrategyType.STABLECOIN_PEG, strategies)
        self.assertIn(ArbStrategyType.SPOT_PERP_FUNDING, strategies)


if __name__ == "__main__":
    unittest.main()

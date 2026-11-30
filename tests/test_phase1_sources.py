"""Phase 1 verification suite: config validation, CEX/DEX normalization, depth/slippage, and filtering."""
from __future__ import annotations

import time
import unittest

from backend.connectors.base import TokenBucketRateLimiter
from backend.connectors.cex_connectors import (
    BinanceConnector,
    BybitConnector,
    CoinbaseConnector,
    KrakenConnector,
    OKXConnector,
    normalize_cex_symbol,
)
from backend.connectors.dex_connectors import DeFiLlamaConnector, DexScreenerConnector, GeckoTerminalConnector
from backend.engine.normalizer import MarketSnapshotAggregator, load_sources_config


class TestPhase1DataSources(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = load_sources_config()
        self.now_ms = int(time.time() * 1000)

    def test_config_completeness(self) -> None:
        for cex in ("binance", "okx", "bybit", "coinbase", "kraken"):
            self.assertIn(cex, self.cfg["cex_sources"])
            self.assertTrue(self.cfg["cex_sources"][cex]["rest_base_url"].startswith("https://"))
        for dex in ("dexscreener", "geckoterminal", "defillama"):
            self.assertIn(dex, self.cfg["dex_sources"])

    def test_symbol_normalization(self) -> None:
        self.assertEqual(normalize_cex_symbol("BTCUSDT")[0], "BTC/USDT")
        self.assertEqual(normalize_cex_symbol("ETH-USDT")[0], "ETH/USDT")
        self.assertEqual(normalize_cex_symbol("XXBTZUSD")[0], "BTC/USD")
        self.assertEqual(normalize_cex_symbol("SOL-USD")[0], "SOL/USD")

    def test_cex_parsers_and_orderbook_slippage(self) -> None:
        binance = BinanceConnector("binance", self.cfg["cex_sources"]["binance"])
        b_quotes = binance.parse_book_tickers(
            [{"symbol": "BTCUSDT", "bidPrice": "95000.0", "bidQty": "1.5", "askPrice": "95010.0", "askQty": "1.2"}],
            now_ms=self.now_ms,
        )
        self.assertEqual(len(b_quotes), 1)
        self.assertEqual(b_quotes[0].symbol, "BTC/USDT")

        okx = OKXConnector("okx", self.cfg["cex_sources"]["okx"])
        o_quotes = okx.parse_tickers(
            {"data": [{"instId": "BTC-USDT", "bidPx": "95050.0", "bidSz": "0.8", "askPx": "95060.0", "askSz": "0.9", "ts": str(self.now_ms)}]},
            now_ms=self.now_ms,
        )
        self.assertEqual(o_quotes[0].bid_price, 95050.0)

        bybit = BybitConnector("bybit", self.cfg["cex_sources"]["bybit"])
        by_quotes = bybit.parse_tickers(
            {"time": self.now_ms, "result": {"list": [{"symbol": "ETHUSDT", "bid1Price": "3400.0", "bid1Size": "10", "ask1Price": "3402.0", "ask1Size": "10"}]}},
            now_ms=self.now_ms,
        )
        self.assertEqual(by_quotes[0].symbol, "ETH/USDT")

        coinbase = CoinbaseConnector("coinbase", self.cfg["cex_sources"]["coinbase"])
        cb_q = coinbase.parse_product_book(
            {"pricebook": {"product_id": "BTC-USD", "bids": [{"price": "95000", "size": "0.5"}], "asks": [{"price": "95010", "size": "0.1"}, {"price": "95050", "size": "1.0"}]}},
            now_ms=self.now_ms,
        )
        self.assertIsNotNone(cb_q)
        eff_px, slip_bps = cb_q.effective_buy_price(notional_usd=30_000)
        self.assertGreater(eff_px, 95010.0)
        self.assertGreater(slip_bps, 0.0)

        kraken = KrakenConnector("kraken", self.cfg["cex_sources"]["kraken"])
        k_quotes = kraken.parse_ticker_result(
            {"result": {"XXBTZUSD": {"a": ["95020.0", "1", "1.0"], "b": ["94990.0", "1", "1.0"]}}},
            now_ms=self.now_ms,
        )
        self.assertEqual(k_quotes[0].symbol, "BTC/USD")

    def test_dex_parsers_and_amm_impact(self) -> None:
        ds = DexScreenerConnector("dexscreener", self.cfg["dex_sources"]["dexscreener"], self.cfg["chains"])
        ds_quotes = ds.parse_pairs(
            {
                "pairs": [
                    {
                        "chainId": "arbitrum",
                        "dexId": "uniswap",
                        "labels": ["v3"],
                        "pairAddress": "0xpool1",
                        "baseToken": {"symbol": "WETH"},
                        "quoteToken": {"symbol": "USDC"},
                        "priceUsd": "3415.50",
                        "liquidity": {"usd": 2_500_000},
                        "volume": {"h24": 8_000_000},
                    }
                ]
            },
            now_ms=self.now_ms,
        )
        self.assertEqual(len(ds_quotes), 1)
        self.assertEqual(ds_quotes[0].symbol, "ETH/USDC")
        self.assertEqual(ds_quotes[0].maker_fee_bps, 5.0)
        eff_px, impact_bps = ds_quotes[0].effective_buy_price(25_000)
        self.assertAlmostEqual(impact_bps, 100.0, places=2)
        self.assertGreater(eff_px, 3415.50)

        gt = GeckoTerminalConnector("geckoterminal", self.cfg["dex_sources"]["geckoterminal"], self.cfg["chains"])
        gt_quotes = gt.parse_pools(
            {
                "data": [
                    {
                        "attributes": {
                            "name": "SOL / USDC 0.25%",
                            "address": "solpool1",
                            "base_token_price_usd": "215.40",
                            "reserve_in_usd": "1200000",
                            "volume_usd": {"h24": "4500000"},
                        },
                        "relationships": {"dex": {"data": {"id": "raydium"}}},
                    }
                ]
            },
            network="solana",
            now_ms=self.now_ms,
        )
        self.assertEqual(gt_quotes[0].symbol, "SOL/USDC")
        self.assertEqual(gt_quotes[0].maker_fee_bps, 25.0)

    def test_aggregator_staleness_liquidity_and_oracle_guards(self) -> None:
        ds = DexScreenerConnector("dexscreener", self.cfg["dex_sources"]["dexscreener"], self.cfg["chains"])
        llama = DeFiLlamaConnector("defillama", self.cfg["dex_sources"]["defillama"])
        oracle = llama.parse_prices({"coins": {"ethereum:0x1": {"symbol": "WETH", "price": 3400.0, "confidence": 0.99}}})

        raw = ds.parse_pairs(
            {
                "pairs": [
                    {"chainId": "ethereum", "dexId": "uniswap", "pairAddress": "0xgood", "baseToken": {"symbol": "WETH"}, "quoteToken": {"symbol": "USDC"}, "priceUsd": "3410.0", "liquidity": {"usd": 500_000}, "volume": {"h24": 1_000_000}},
                    {"chainId": "ethereum", "dexId": "uniswap", "pairAddress": "0xlow", "baseToken": {"symbol": "WETH"}, "quoteToken": {"symbol": "USDC"}, "priceUsd": "3900.0", "liquidity": {"usd": 5_000}, "volume": {"h24": 1_000}},
                    {"chainId": "ethereum", "dexId": "uniswap", "pairAddress": "0xoutlier", "baseToken": {"symbol": "WETH"}, "quoteToken": {"symbol": "USDC"}, "priceUsd": "4500.0", "liquidity": {"usd": 500_000}, "volume": {"h24": 1_000_000}},
                ]
            },
            now_ms=self.now_ms,
        )
        # Add one stale quote
        stale_q = ds.parse_pairs(
            {"pairs": [{"chainId": "base", "dexId": "aerodrome", "pairAddress": "0xstale", "baseToken": {"symbol": "WETH"}, "quoteToken": {"symbol": "USDC"}, "priceUsd": "3405.0", "liquidity": {"usd": 500_000}, "volume": {"h24": 1_000_000}}]},
            now_ms=self.now_ms - 60_000,
        )
        agg = MarketSnapshotAggregator(self.cfg)
        matrix, stats = agg.build_matrix(raw + stale_q, oracle_prices=oracle, now_ms=self.now_ms)
        self.assertEqual(stats["accepted"], 1)
        self.assertEqual(stats["rejected_low_liq"], 1)
        self.assertEqual(stats["rejected_oracle_outlier"], 1)
        self.assertEqual(stats["rejected_stale"], 1)
        self.assertEqual(matrix.total_quotes(), 1)

    def test_rate_limiter_nonblocking(self) -> None:
        rl = TokenBucketRateLimiter(rate_per_min=60)
        self.assertTrue(rl.acquire(wait=False))


if __name__ == "__main__":
    unittest.main()

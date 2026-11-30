"""Phase 4 end-to-end verification: deployment artifacts, Vercel entrypoint, raw payload -> ranked alerts."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler
import json
from pathlib import Path
import time
import unittest

from api.index import handler as vercel_handler
from backend.connectors.cex_connectors import BinanceConnector, OKXConnector
from backend.connectors.dex_connectors import DeFiLlamaConnector, DexScreenerConnector
from backend.engine.alerts import AlertDispatcher
from backend.engine.arbitrage_finder import ArbitrageDiscoveryEngine
from backend.engine.normalizer import MarketSnapshotAggregator, load_sources_config

ROOT = Path(__file__).resolve().parents[1]


class TestPhase4EndToEnd(unittest.TestCase):
    def test_deployment_artifacts_exist(self) -> None:
        required = [
            "README.md",
            "docs/DEPLOYMENT_GUIDE.md",
            "Dockerfile",
            "docker-compose.yml",
            "render.yaml",
            "vercel.json",
            "api/index.py",
            "requirements.txt",
            ".env.example",
            ".gitignore",
            ".github/workflows/ci.yml",
            ".github/workflows/pages.yml",
            "config/sources.json",
            "frontend/index.html",
        ]
        for rel in required:
            self.assertTrue((ROOT / rel).exists(), f"Missing deployment file: {rel}")

        self.assertTrue(issubclass(vercel_handler, BaseHTTPRequestHandler))
        with open(ROOT / "vercel.json", "r", encoding="utf-8") as f:
            vcfg = json.load(f)
            self.assertIn("rewrites", vcfg)

    def test_full_pipeline_raw_payload_to_ranked_alerts(self) -> None:
        cfg = load_sources_config()
        now_ms = int(time.time() * 1000)

        binance = BinanceConnector("binance", cfg["cex_sources"]["binance"])
        okx = OKXConnector("okx", cfg["cex_sources"]["okx"])
        ds = DexScreenerConnector("dexscreener", cfg["dex_sources"]["dexscreener"], cfg["chains"])
        llama = DeFiLlamaConnector("defillama", cfg["dex_sources"]["defillama"])

        q_bin = binance.parse_book_tickers(
            [
                {"symbol": "ETHUSDT", "bidPrice": "3400.0", "bidQty": "20", "askPrice": "3401.0", "askQty": "20"},
                {"symbol": "BTCUSDT", "bidPrice": "95000.0", "bidQty": "3", "askPrice": "95010.0", "askQty": "3"},
            ],
            now_ms=now_ms,
        )
        q_okx = okx.parse_tickers(
            {"data": [{"instId": "BTC-USDT", "bidPx": "95580.0", "bidSz": "2", "askPx": "95600.0", "askSz": "2", "ts": str(now_ms)}]},
            now_ms=now_ms,
        )
        q_dex = ds.parse_pairs(
            {
                "pairs": [
                    {
                        "chainId": "arbitrum",
                        "dexId": "uniswap",
                        "labels": ["v3"],
                        "pairAddress": "0xethusdt",
                        "baseToken": {"symbol": "WETH"},
                        "quoteToken": {"symbol": "USDT"},
                        "priceUsd": "3450.0",
                        "liquidity": {"usd": 6_000_000},
                        "volume": {"h24": 25_000_000},
                    }
                ]
            },
            now_ms=now_ms,
        )
        oracle = llama.parse_prices(
            {
                "coins": {
                    "ethereum:0xbtc": {"symbol": "WBTC", "price": 95200.0, "confidence": 0.99},
                    "ethereum:0xeth": {"symbol": "WETH", "price": 3420.0, "confidence": 0.99},
                }
            }
        )

        agg = MarketSnapshotAggregator(cfg)
        matrix, stats = agg.build_matrix(q_bin + q_okx + q_dex, oracle_prices=oracle, now_ms=now_ms)
        self.assertEqual(stats["accepted"], 4)

        finder = ArbitrageDiscoveryEngine(cfg)
        opps = finder.discover_all(matrix, notional_usd=10_000.0, min_net_profit_usd=5.0)
        self.assertGreaterEqual(len(opps), 2)
        self.assertEqual(opps[0].rank, 1)

        dispatcher = AlertDispatcher(min_score=20.0, min_net_profit_usd=5.0, cooldown_sec=30.0)
        alerts = dispatcher.dispatch(opps, now_sec=5000.0)
        self.assertEqual(len(alerts), len(opps))
        self.assertIn("净利", alerts[0].message)


if __name__ == "__main__":
    unittest.main()

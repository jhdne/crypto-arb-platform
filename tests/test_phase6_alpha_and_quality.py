"""Verification suite for structured 20-channel sources, 2-hour quality monitor, Strategy Lab, and HTTP APIs."""
from __future__ import annotations

import json
import threading
import time
import unittest
from urllib.request import urlopen

from backend.connectors.alpha_connectors import CoWProtocolConnector, HyperliquidConnector, LiFiConnector, PendleConnector
from backend.engine.normalizer import load_sources_config
from backend.engine.quality_monitor import SourceQualityMonitor
from backend.engine.strategy_lab import StrategyDiscoveryLab
from backend.server import create_server


class TestAlphaSourcesQualityAndLab(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = load_sources_config()

    def test_20_structured_channels_and_alpha_parsers(self) -> None:
        total = len(self.cfg["cex_sources"]) + len(self.cfg["dex_sources"]) + len(self.cfg["alpha_sources"])
        self.assertEqual(total, 20)
        self.assertEqual(self.cfg["quality_check_interval_sec"], 7200)

        hl = HyperliquidConnector("hyperliquid", self.cfg["alpha_sources"]["hyperliquid"])
        parsed_hl = hl.parse_meta_and_asset_ctxs([{"universe": [{"name": "ETH"}]}, [{"markPx": "3450", "oraclePx": "3440", "funding": "0.00005", "dayNtlVlm": "50000000"}]])
        self.assertEqual(parsed_hl[0]["symbol"], "ETH/USDT")
        self.assertGreater(parsed_hl[0]["premium_bps"], 0.0)

        pendle = PendleConnector("pendle", self.cfg["alpha_sources"]["pendle"])
        mkts = pendle.parse_markets({"markets": [{"address": "0xpt", "chainId": 42161, "name": "PT-weETH", "expiry": time.time() + 86400 * 60, "impliedApy": 0.145, "underlyingApy": 0.035, "pt": {"price": {"usd": 3320}}, "liquidity": {"usd": 2_000_000}}]})
        self.assertEqual(len(mkts), 1)

        cow = CoWProtocolConnector("cowswap", self.cfg["alpha_sources"]["cowswap"])
        self.assertIsNotNone(cow.parse_quote({"protocolFeeBps": "2", "quote": {"buyAmount": "3460000000"}}, "ETH", "USDC", 1.0, 6))

        lifi = LiFiConnector("lifi", self.cfg["alpha_sources"]["lifi"])
        self.assertIsNotNone(lifi.parse_quote({"estimate": {"toAmount": "3440000000", "gasCosts": [{"amountUSD": "0.25"}]}}, "ETH", "USDC", "arbitrum", 1.0, 6))

    def test_two_hour_quality_monitor_schedule_and_grading(self) -> None:
        mon = SourceQualityMonitor(self.cfg, interval_sec=7200)
        t0 = 1_700_000_000_000
        self.assertTrue(mon.is_due(t0))
        reports = mon.evaluate_all(now_ms=t0)
        self.assertEqual(len(reports), 20)
        self.assertFalse(mon.is_due(t0 + 3600 * 1000))       # 1h later: not due
        self.assertTrue(mon.is_due(t0 + 7200 * 1000))        # 2h later: due again!
        grades = {r.source_id: r.grade for r in reports}
        self.assertEqual(grades["binance"], "A")
        self.assertEqual(grades["oneinch"], "D")             # Missing key => Grade D

    def test_strategy_discovery_lab_promotion_gate(self) -> None:
        lab = StrategyDiscoveryLab(min_sharpe=1.2, min_win_rate_pct=55.0, max_drawdown_pct=5.0)
        results = lab.run_discovery_cycle()
        promoted = [s for s in results if s.status == "PROMOTED"]
        rejected = [s for s in results if s.status == "REJECTED"]
        self.assertEqual(len(promoted), 3)
        self.assertEqual(len(rejected), 1)
        self.assertIsNotNone(rejected[0].rejection_reason)

    def test_quality_and_lab_http_endpoints(self) -> None:
        srv = create_server("127.0.0.1", 0)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            with urlopen(f"http://127.0.0.1:{port}/api/sources/quality?refresh=1") as r:
                q_data = json.loads(r.read().decode("utf-8"))
                self.assertEqual(q_data["interval_sec"], 7200)
                self.assertEqual(len(q_data["reports"]), 20)
            with urlopen(f"http://127.0.0.1:{port}/api/strategies/lab") as r:
                l_data = json.loads(r.read().decode("utf-8"))
                self.assertEqual(l_data["promoted_count"], 3)
                self.assertEqual(l_data["rejected_count"], 1)
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()

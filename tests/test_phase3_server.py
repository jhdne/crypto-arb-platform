"""Phase 3 verification suite: HTTP server + Vercel rewrite simulation (/api/index?__path=...)."""
from __future__ import annotations

import json
import threading
import unittest
from urllib.request import urlopen

from backend.server import create_server


class TestPhase3Server(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = create_server("127.0.0.1", 0)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def test_frontend_and_api_endpoints(self) -> None:
        base = f"http://127.0.0.1:{self.port}"
        for path in ("/", "/api/index", "/api/index?__path=/"):
            with urlopen(f"{base}{path}") as r:
                self.assertEqual(r.status, 200)
                html = r.read().decode("utf-8")
                self.assertIn("NEXUS ARB", html)

        with urlopen(f"{base}/api/health") as r:
            data = json.loads(r.read().decode("utf-8"))
            self.assertEqual(data["status"], "ok")
            self.assertEqual(len(data["sources"]), 20)

        with urlopen(f"{base}/api/index?__path=/api/opportunities&notional=10000&min_profit=1") as r:
            data = json.loads(r.read().decode("utf-8"))
            self.assertGreater(data["opportunities_count"], 0)
            self.assertIn("market_regime", data)
            strategies = {o["strategy_type"] for o in data["opportunities"]}
            self.assertIn("CEX_CEX", strategies)
            self.assertIn("CEX_DEX", strategies)
            self.assertIn("DEX_DEX", strategies)
            self.assertIn("TRIANGULAR", strategies)
            self.assertIn("STABLECOIN_PEG", strategies)
            self.assertIn("SPOT_PERP_FUNDING", strategies)

        with urlopen(f"{base}/api/matrix") as r:
            data = json.loads(r.read().decode("utf-8"))
            self.assertIn("BTC/USDT", data["symbols"])


if __name__ == "__main__":
    unittest.main()

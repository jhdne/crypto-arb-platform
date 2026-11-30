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
                self.assertIn("everypercent", html)

        with urlopen(f"{base}/api/health") as r:
            data = json.loads(r.read().decode("utf-8"))
            self.assertEqual(data["status"], "ok")
            self.assertEqual(len(data["sources"]), 20)

        with urlopen(f"{base}/api/index?__path=/api/opportunities&notional=10000&min_profit=1&max_hops=10") as r:
            data = json.loads(r.read().decode("utf-8"))
            self.assertGreater(data["opportunities_count"], 3)
            self.assertIn("market_regime", data)
            self.assertGreaterEqual(data["symbols_scanned"], 24)
            strategies = {o["strategy_type"] for o in data["opportunities"]}
            self.assertTrue(len(strategies) >= 2)

        with urlopen(f"{base}/api/matrix") as r:
            data = json.loads(r.read().decode("utf-8"))
            self.assertGreaterEqual(len(data["symbols"]), 24)


if __name__ == "__main__":
    unittest.main()

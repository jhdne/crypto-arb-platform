"""HTTP API & minimalist server with Vercel rewrite path support, 20-channel 2h quality monitor, and Strategy Lab."""
from __future__ import annotations

from dataclasses import asdict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import time
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs, urlparse

from backend.engine.alerts import AlertDispatcher
from backend.engine.arbitrage_finder import ArbitrageDiscoveryEngine, PerpFundingQuote
from backend.engine.normalizer import MarketSnapshotAggregator, load_sources_config
from backend.engine.quality_monitor import SourceQualityMonitor
from backend.engine.strategy_lab import StrategyDiscoveryLab
from backend.models.market import DataSourceHealth, MarketMatrix, NormalizedQuote, OrderBookLevel, VenueType

ROOT_DIR = Path(__file__).resolve().parents[1]
FRONTEND_HTML = ROOT_DIR / "frontend" / "index.html"

_CFG = load_sources_config()
_QUALITY_MONITOR = SourceQualityMonitor(_CFG, interval_sec=int(_CFG.get("quality_check_interval_sec", 7200)))
_STRATEGY_LAB = StrategyDiscoveryLab()


def build_demo_matrix(now_ms: Optional[int] = None) -> tuple[MarketMatrix, List[DataSourceHealth], List[PerpFundingQuote]]:
    ts = now_ms or int(time.time() * 1000)
    quotes: List[NormalizedQuote] = [
        NormalizedQuote("binance", "Binance", VenueType.CEX, "BTC/USDT", "BTC", "USDT", 95120.0, 95130.0, 1.8, 1.5,
                        [OrderBookLevel(95120.0, 1.8)], [OrderBookLevel(95130.0, 1.5)], 10.0, 10.0, liquidity_usd=650_000.0, volume_24h_usd=1_800_000_000.0, timestamp_ms=ts),
        NormalizedQuote("okx", "OKX", VenueType.CEX, "BTC/USDT", "BTC", "USDT", 95480.0, 95495.0, 1.4, 1.6,
                        [OrderBookLevel(95480.0, 1.4)], [OrderBookLevel(95495.0, 1.6)], 8.0, 10.0, liquidity_usd=520_000.0, volume_24h_usd=920_000_000.0, timestamp_ms=ts),
        NormalizedQuote("gateio", "Gate.io", VenueType.CEX, "BTC/USDC", "BTC", "USDC", 95590.0, 95610.0, 1.2, 1.2,
                        [OrderBookLevel(95590.0, 1.2)], [OrderBookLevel(95610.0, 1.2)], 10.0, 10.0, liquidity_usd=410_000.0, volume_24h_usd=350_000_000.0, timestamp_ms=ts),
        NormalizedQuote("binance", "Binance", VenueType.CEX, "ETH/USDC", "ETH", "USDC", 3410.0, 3411.5, 45.0, 40.0,
                        [OrderBookLevel(3410.0, 45.0)], [OrderBookLevel(3411.5, 40.0)], 10.0, 10.0, liquidity_usd=550_000.0, volume_24h_usd=980_000_000.0, timestamp_ms=ts),
        NormalizedQuote("uniswap@arbitrum", "Uniswap V3 (Arb)", VenueType.DEX, "ETH/USDC", "ETH", "USDC", 3452.0, 3452.0, 0.0, 0.0,
                        maker_fee_bps=5.0, taker_fee_bps=5.0, chain="arbitrum", dex_id="uniswap", liquidity_usd=8_500_000.0, volume_24h_usd=42_000_000.0, gas_cost_usd=0.05, timestamp_ms=ts),
        NormalizedQuote("cowswap@ethereum", "CoW Solver (ETH)", VenueType.DEX, "ETH/USDC", "ETH", "USDC", 3461.0, 3461.0, 0.0, 0.0,
                        maker_fee_bps=0.0, taker_fee_bps=2.0, chain="ethereum", dex_id="cowswap", liquidity_usd=4_000_000.0, volume_24h_usd=30_000_000.0, gas_cost_usd=0.0, timestamp_ms=ts),
        NormalizedQuote("raydium@solana", "Raydium (Sol)", VenueType.DEX, "SOL/USDC", "SOL", "USDC", 212.40, 212.40, 0.0, 0.0,
                        maker_fee_bps=25.0, taker_fee_bps=25.0, chain="solana", dex_id="raydium", liquidity_usd=3_800_000.0, volume_24h_usd=26_000_000.0, gas_cost_usd=0.01, timestamp_ms=ts),
        NormalizedQuote("orca@solana", "Orca (Sol)", VenueType.DEX, "SOL/USDC", "SOL", "USDC", 217.10, 217.10, 0.0, 0.0,
                        maker_fee_bps=20.0, taker_fee_bps=20.0, chain="solana", dex_id="orca", liquidity_usd=3_100_000.0, volume_24h_usd=19_000_000.0, gas_cost_usd=0.01, timestamp_ms=ts),
        NormalizedQuote("binance", "Binance", VenueType.CEX, "ETH/BTC", "ETH", "BTC", 1.0 / 27.65, 1.0 / 27.64, 120.0, 120.0,
                        [OrderBookLevel(1.0 / 27.65, 120.0)], [OrderBookLevel(1.0 / 27.64, 120.0)], 10.0, 10.0, liquidity_usd=600_000.0, volume_24h_usd=150_000_000.0, timestamp_ms=ts),
        NormalizedQuote("binance", "Binance", VenueType.CEX, "ETH/USDT", "ETH", "USDT", 3475.0, 3476.0, 60.0, 60.0,
                        [OrderBookLevel(3475.0, 60.0)], [OrderBookLevel(3476.0, 60.0)], 10.0, 10.0, liquidity_usd=700_000.0, volume_24h_usd=1_100_000_000.0, timestamp_ms=ts),
    ]
    perp_quotes = [
        PerpFundingQuote("binance", "Binance", "BTC/USDT", mark_price=95340.0, funding_rate_8h=0.00045),
        PerpFundingQuote("hyperliquid", "Hyperliquid", "ETH/USDT", mark_price=3482.0, funding_rate_8h=0.00052),
    ]

    if _QUALITY_MONITOR.is_due(ts):
        _QUALITY_MONITOR.evaluate_all(now_ms=ts)

    health = [
        DataSourceHealth(r.source_id, r.healthy, r.latency_ms, r.checked_at_ms, 1 if r.healthy else 0, None if r.healthy else r.note)
        for r in _QUALITY_MONITOR.latest_reports
    ]
    agg = MarketSnapshotAggregator(_CFG)
    matrix, _ = agg.build_matrix(quotes, health_records=health, now_ms=ts)
    return matrix, health, perp_quotes


def run_scan_payload(notional_usd: float = 10_000.0, min_profit_usd: float = 1.0, strategy_filter: str = "ALL") -> Dict[str, Any]:
    matrix, health, perp_quotes = build_demo_matrix()
    finder = ArbitrageDiscoveryEngine(_CFG)
    regime = finder.detect_market_regime(matrix)
    opps = finder.discover_all(matrix, notional_usd=notional_usd, min_net_profit_usd=min_profit_usd, include_triangular=True, perp_quotes=perp_quotes)
    if strategy_filter and strategy_filter != "ALL":
        opps = [o for o in opps if o.strategy_type.value == strategy_filter]
        for idx, o in enumerate(opps, start=1):
            o.rank = idx

    dispatcher = AlertDispatcher(min_score=25.0, min_net_profit_usd=min_profit_usd, cooldown_sec=0.0)
    alerts = dispatcher.dispatch(opps)

    return {
        "timestamp_ms": matrix.captured_at_ms,
        "market_regime": regime.value,
        "notional_usd": notional_usd,
        "opportunities_count": len(opps),
        "opportunities": [asdict(o) for o in opps],
        "alerts": [asdict(a) for a in alerts],
        "health": [asdict(h) for h in health],
    }


class ArbitrageHTTPHandler(BaseHTTPRequestHandler):
    def _send_json(self, payload: Any, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, html_bytes: bytes, status: int = 200) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(html_bytes)))
        self.end_headers()
        self.wfile.write(html_bytes)

    def log_message(self, format: str, *args: Any) -> None:
        return

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        qs = parse_qs(parsed.query)
        # Support Vercel rewrite (__path) or direct /api/index invocation
        route_path = qs.get("__path", [parsed.path])[0]
        if route_path == "/api/index":
            route_path = "/"

        if route_path in ("", "/", "/index.html"):
            if FRONTEND_HTML.exists():
                self._send_html(FRONTEND_HTML.read_bytes())
            else:
                self._send_json({"error": "Frontend not built"}, status=HTTPStatus.NOT_FOUND)
            return
        if route_path == "/api/health":
            _, health, _ = build_demo_matrix()
            self._send_json({"status": "ok", "sources": [asdict(h) for h in health]})
            return
        if route_path == "/api/sources/quality":
            force = qs.get("refresh", ["0"])[0] == "1"
            if force or _QUALITY_MONITOR.is_due():
                _QUALITY_MONITOR.evaluate_all()
            self._send_json({
                "interval_sec": _QUALITY_MONITOR.interval_sec,
                "last_run_ms": _QUALITY_MONITOR.last_run_ms,
                "reports": [asdict(r) for r in _QUALITY_MONITOR.latest_reports],
            })
            return
        if route_path == "/api/strategies/lab":
            results = _STRATEGY_LAB.run_discovery_cycle()
            self._send_json({
                "promoted_count": sum(1 for s in results if s.status == "PROMOTED"),
                "rejected_count": sum(1 for s in results if s.status == "REJECTED"),
                "strategies": [asdict(s) for s in results],
            })
            return
        if route_path == "/api/opportunities":
            notional = float(qs.get("notional", ["10000"])[0])
            min_profit = float(qs.get("min_profit", ["1"])[0])
            strategy = qs.get("strategy", ["ALL"])[0]
            self._send_json(run_scan_payload(notional_usd=notional, min_profit_usd=min_profit, strategy_filter=strategy))
            return
        if route_path == "/api/matrix":
            matrix, _, _ = build_demo_matrix()
            self._send_json({"captured_at_ms": matrix.captured_at_ms, "symbols": {k: [asdict(q) for q in v] for k, v in matrix.quotes_by_symbol.items()}})
            return
        self._send_json({"error": "Not found", "path": route_path}, status=HTTPStatus.NOT_FOUND)


def create_server(host: str = "0.0.0.0", port: int = 8080) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), ArbitrageHTTPHandler)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    server = create_server("0.0.0.0", port)
    print(f"Crypto Arbitrage Platform running at http://localhost:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.server_close()

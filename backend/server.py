"""HTTP API & minimalist server with arbitrary 2..10-hop Beam Search, live full-market scan, 2h quality monitor & Lab."""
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
from backend.engine.beam_arb import AdaptiveBeamArbitrageFinder
from backend.engine.live_universe import build_dynamic_multimarket_snapshot, fetch_live_universe
from backend.engine.normalizer import MarketSnapshotAggregator, load_sources_config
from backend.engine.quality_monitor import SourceQualityMonitor
from backend.engine.strategy_lab import StrategyDiscoveryLab
from backend.models.market import DataSourceHealth, MarketMatrix

ROOT_DIR = Path(__file__).resolve().parents[1]
FRONTEND_HTML = ROOT_DIR / "frontend" / "index.html"

_CFG = load_sources_config()
_QUALITY_MONITOR = SourceQualityMonitor(_CFG, interval_sec=int(_CFG.get("quality_check_interval_sec", 7200)))
_STRATEGY_LAB = StrategyDiscoveryLab()
_BEAM_FINDER = AdaptiveBeamArbitrageFinder(_CFG)


def build_demo_matrix(now_ms: Optional[int] = None, live: bool = False) -> tuple[MarketMatrix, List[DataSourceHealth], List[PerpFundingQuote], str]:
    ts = now_ms or int(time.time() * 1000)
    source_mode = "dynamic_universe"
    perp_quotes: List[PerpFundingQuote] = []

    if live:
        live_quotes, _, live_perps, ok = fetch_live_universe(_CFG)
        if ok:
            agg = MarketSnapshotAggregator(_CFG)
            matrix, _ = agg.build_matrix(live_quotes, now_ms=ts)
            perp_quotes = live_perps
            source_mode = "live_public_api"
        else:
            matrix, perp_quotes = build_dynamic_multimarket_snapshot(_CFG)
    else:
        matrix, perp_quotes = build_dynamic_multimarket_snapshot(_CFG)

    if _QUALITY_MONITOR.is_due(ts):
        _QUALITY_MONITOR.evaluate_all(now_ms=ts)

    health = [
        DataSourceHealth(r.source_id, r.healthy, r.latency_ms, r.checked_at_ms, 1 if r.healthy else 0, None if r.healthy else r.note)
        for r in _QUALITY_MONITOR.latest_reports
    ]
    return matrix, health, perp_quotes, source_mode


def run_scan_payload(
    notional_usd: float = 10_000.0,
    min_profit_usd: float = 1.0,
    strategy_filter: str = "ALL",
    max_hops: int = 10,
    live: bool = False,
) -> Dict[str, Any]:
    matrix, health, perp_quotes, source_mode = build_demo_matrix(live=live)
    finder = ArbitrageDiscoveryEngine(_CFG)
    regime = finder.detect_market_regime(matrix)

    base_opps = finder.discover_all(
        matrix,
        notional_usd=notional_usd,
        min_net_profit_usd=min_profit_usd,
        include_triangular=False,
        perp_quotes=perp_quotes,
    )

    beam_opps = _BEAM_FINDER.find_multihop_cycles(
        matrix,
        notional_usd=notional_usd,
        min_hops=2,
        max_hops=max(2, min(10, max_hops)),
        beam_width=40,
        min_net_profit_usd=min_profit_usd,
        regime=regime,
    )

    merged: Dict[str, Any] = {}
    for o in base_opps + beam_opps:
        if o.opportunity_id not in merged or o.opportunity_score > merged[o.opportunity_id].opportunity_score:
            merged[o.opportunity_id] = o

    all_opps = sorted(merged.values(), key=lambda o: (o.opportunity_score, o.profit.net_profit_usd), reverse=True)
    if strategy_filter and strategy_filter != "ALL":
        if strategy_filter == "MULTI_HOP":
            opps = [o for o in all_opps if len(o.legs) >= 3][:40]
        else:
            opps = [o for o in all_opps if o.strategy_type.value == strategy_filter][:40]
    else:
        # Preserve diversity: top 25 pairwise + top 25 multi-hop (3..10 hops)
        two_hop = [o for o in all_opps if len(o.legs) <= 2][:25]
        multi_hop = [o for o in all_opps if len(o.legs) >= 3][:25]
        opps = sorted(two_hop + multi_hop, key=lambda o: (o.opportunity_score, o.profit.net_profit_usd), reverse=True)

    for idx, o in enumerate(opps, start=1):
        o.rank = idx

    dispatcher = AlertDispatcher(min_score=25.0, min_net_profit_usd=min_profit_usd, cooldown_sec=0.0)
    alerts = dispatcher.dispatch(opps)

    return {
        "timestamp_ms": matrix.captured_at_ms,
        "source_mode": source_mode,
        "market_regime": regime.value,
        "symbols_scanned": len(matrix.all_symbols()),
        "quotes_scanned": matrix.total_quotes(),
        "max_hops": max_hops,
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
            _, health, _, _ = build_demo_matrix()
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
            max_hops = int(qs.get("max_hops", ["10"])[0])
            live = qs.get("live", ["0"])[0] == "1"
            self._send_json(run_scan_payload(notional_usd=notional, min_profit_usd=min_profit, strategy_filter=strategy, max_hops=max_hops, live=live))
            return
        if route_path == "/api/matrix":
            matrix, _, _, _ = build_demo_matrix()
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

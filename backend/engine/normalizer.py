"""Market snapshot aggregator with staleness, liquidity, and oracle-deviation guards."""
from __future__ import annotations

import json
from pathlib import Path
import time
from typing import Any, Dict, List, Optional

from backend.models.market import DataSourceHealth, MarketMatrix, NormalizedQuote, VenueType


def load_sources_config(config_path: Optional[Path] = None) -> Dict[str, Any]:
    path = config_path or (Path(__file__).resolve().parents[2] / "config" / "sources.json")
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


class MarketSnapshotAggregator:
    """Validates, filters, and aggregates CEX & DEX quotes into a clean MarketMatrix."""

    def __init__(self, config: Dict[str, Any]) -> None:
        self.config = config
        self.staleness_threshold_ms = int(config.get("staleness_threshold_ms", 15_000))
        self.min_dex_liquidity_usd = float(config.get("min_dex_liquidity_usd", 50_000))
        self.min_dex_volume_24h_usd = float(config.get("min_dex_volume_24h_usd", 20_000))

    def build_matrix(
        self,
        quotes: List[NormalizedQuote],
        health_records: Optional[List[DataSourceHealth]] = None,
        oracle_prices: Optional[Dict[str, float]] = None,
        now_ms: Optional[int] = None,
        max_oracle_deviation_pct: float = 15.0,
    ) -> tuple[MarketMatrix, Dict[str, int]]:
        ref_ms = now_ms or int(time.time() * 1000)
        matrix = MarketMatrix(captured_at_ms=ref_ms)
        if health_records:
            for h in health_records:
                matrix.health_by_source[h.source_id] = h

        stats = {"accepted": 0, "rejected_stale": 0, "rejected_low_liq": 0, "rejected_oracle_outlier": 0}

        for q in quotes:
            if q.is_stale(now_ms=ref_ms, max_age_ms=self.staleness_threshold_ms):
                stats["rejected_stale"] += 1
                continue

            if q.venue_type == VenueType.DEX:
                if q.liquidity_usd < self.min_dex_liquidity_usd or q.volume_24h_usd < self.min_dex_volume_24h_usd:
                    stats["rejected_low_liq"] += 1
                    continue

            if oracle_prices and q.quote_asset in ("USD", "USDT", "USDC"):
                oracle_key = f"{q.base_asset}/USD"
                if oracle_key in oracle_prices and oracle_prices[oracle_key] > 0:
                    dev_pct = abs(q.mid_price - oracle_prices[oracle_key]) / oracle_prices[oracle_key] * 100.0
                    if dev_pct > max_oracle_deviation_pct:
                        stats["rejected_oracle_outlier"] += 1
                        continue

            matrix.add_quote(q)
            stats["accepted"] += 1

        return matrix, stats

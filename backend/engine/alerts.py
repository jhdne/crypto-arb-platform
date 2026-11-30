"""Ranked opportunity alerting engine with severity classification and cooldown deduplication."""
from __future__ import annotations

import time
from typing import Dict, List, Optional

from backend.models.arbitrage import AlertSeverity, ArbitrageAlert, ArbitrageOpportunity


class AlertDispatcher:
    """Generates ranked alerts for qualifying opportunities with cooldown deduplication."""

    def __init__(
        self,
        min_score: float = 30.0,
        min_net_profit_usd: float = 5.0,
        cooldown_sec: float = 30.0,
    ) -> None:
        self.min_score = min_score
        self.min_net_profit_usd = min_net_profit_usd
        self.cooldown_sec = cooldown_sec
        self._last_alert_ts: Dict[str, float] = {}

    def classify_severity(self, opp: ArbitrageOpportunity) -> AlertSeverity:
        if opp.opportunity_score >= 75.0 or opp.profit.net_profit_usd >= 200.0:
            return AlertSeverity.CRITICAL
        if opp.opportunity_score >= 55.0 or opp.profit.net_profit_usd >= 50.0:
            return AlertSeverity.HIGH
        if opp.opportunity_score >= self.min_score:
            return AlertSeverity.MEDIUM
        return AlertSeverity.INFO

    def dispatch(
        self,
        ranked_opportunities: List[ArbitrageOpportunity],
        now_sec: Optional[float] = None,
    ) -> List[ArbitrageAlert]:
        now = now_sec if now_sec is not None else time.monotonic()
        alerts: List[ArbitrageAlert] = []

        for opp in ranked_opportunities:
            if opp.opportunity_score < self.min_score or opp.profit.net_profit_usd < self.min_net_profit_usd:
                continue

            last_ts = self._last_alert_ts.get(opp.opportunity_id)
            if last_ts is not None and (now - last_ts) < self.cooldown_sec:
                continue

            severity = self.classify_severity(opp)
            self._last_alert_ts[opp.opportunity_id] = now

            msg = (
                f"[#{opp.rank} | {severity.value} | 评分 {opp.opportunity_score:.1f}] "
                f"{opp.title} | 净利 ${opp.profit.net_profit_usd:.2f} "
                f"({opp.profit.net_roi_pct:.2f}%) | 预估窗口 {opp.window.estimated_window_sec:.1f}s"
            )
            alerts.append(
                ArbitrageAlert(
                    alert_id=f"alert:{opp.opportunity_id}:{int(now * 1000)}",
                    severity=severity,
                    rank=opp.rank,
                    opportunity_id=opp.opportunity_id,
                    strategy_type=opp.strategy_type,
                    title=opp.title,
                    net_profit_usd=opp.profit.net_profit_usd,
                    net_roi_pct=opp.profit.net_roi_pct,
                    estimated_window_sec=opp.window.estimated_window_sec,
                    score=opp.opportunity_score,
                    message=msg,
                )
            )
        return alerts

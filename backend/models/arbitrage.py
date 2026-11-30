"""Arbitrage opportunity, cost breakdown, window estimate, market regime, and alert models."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import time
from typing import Dict, List, Optional


class ArbStrategyType(str, Enum):
    CEX_CEX = "CEX_CEX"
    DEX_DEX = "DEX_DEX"
    CEX_DEX = "CEX_DEX"
    TRIANGULAR = "TRIANGULAR"
    STABLECOIN_PEG = "STABLECOIN_PEG"
    SPOT_PERP_FUNDING = "SPOT_PERP_FUNDING"
    CROSS_VENUE_FUNDING_SPREAD = "CROSS_VENUE_FUNDING_SPREAD"
    CASH_AND_CARRY_BASIS = "CASH_AND_CARRY_BASIS"


class MarketRegime(str, Enum):
    CALM = "CALM"
    VOLATILE = "VOLATILE"
    EXTREME = "EXTREME"


class ExecutionUrgency(str, Enum):
    CRITICAL = "CRITICAL"
    FAST = "FAST"
    MODERATE = "MODERATE"


class AlertSeverity(str, Enum):
    CRITICAL = "CRITICAL"
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    INFO = "INFO"


@dataclass
class ArbLeg:
    step_index: int
    venue_id: str
    venue_name: str
    venue_type: str
    symbol: str
    side: str
    from_asset: str
    to_asset: str
    quoted_price: float
    effective_price: float
    slippage_bps: float
    fee_bps: float
    fee_usd: float
    gas_usd: float = 0.0
    chain: Optional[str] = None
    liquidity_usd: float = 0.0
    available_depth_usd: float = 0.0
    trade_url: str = ""


@dataclass
class ProfitBreakdown:
    notional_usd: float
    gross_spread_bps: float
    gross_profit_usd: float
    trading_fees_usd: float
    slippage_cost_usd: float
    gas_cost_usd: float
    transfer_bridge_cost_usd: float
    net_profit_usd: float
    net_roi_bps: float
    net_roi_pct: float


@dataclass
class WindowEstimate:
    estimated_window_sec: float
    min_window_sec: float
    max_window_sec: float
    urgency: ExecutionUrgency
    confidence: str
    rationale: str


@dataclass
class ArbitrageOpportunity:
    opportunity_id: str
    strategy_type: ArbStrategyType
    title: str
    path_summary: str
    legs: List[ArbLeg]
    profit: ProfitBreakdown
    window: WindowEstimate
    max_executable_usd: float
    opportunity_score: float
    rank: int = 0
    market_regime: MarketRegime = MarketRegime.CALM
    risk_flags: List[str] = field(default_factory=list)
    detected_at_ms: int = field(default_factory=lambda: int(time.time() * 1000))


@dataclass
class ArbitrageAlert:
    alert_id: str
    severity: AlertSeverity
    rank: int
    opportunity_id: str
    strategy_type: ArbStrategyType
    title: str
    net_profit_usd: float
    net_roi_pct: float
    estimated_window_sec: float
    score: float
    message: str
    created_at_ms: int = field(default_factory=lambda: int(time.time() * 1000))
    metadata: Dict[str, object] = field(default_factory=dict)

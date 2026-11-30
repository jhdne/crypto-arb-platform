"""Evaluation engine with market-regime adaptive scoring, window duration, and net profit breakdown."""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional

from backend.models.arbitrage import (
    ArbLeg,
    ArbStrategyType,
    ArbitrageOpportunity,
    ExecutionUrgency,
    MarketRegime,
    ProfitBreakdown,
    WindowEstimate,
)
from backend.models.market import NormalizedQuote, VenueType


def estimate_window_duration(
    strategy: ArbStrategyType,
    legs: List[ArbLeg],
    gross_spread_bps: float,
    chains_config: Dict[str, Any],
) -> WindowEstimate:
    chains = [leg.chain for leg in legs if leg.chain]
    unique_chains = set(chains)
    block_times = [float((chains_config.get(c) or {}).get("avg_block_time_sec", 2.0)) for c in chains]
    avg_block = sum(block_times) / len(block_times) if block_times else 0.0

    if strategy == ArbStrategyType.TRIANGULAR and all(l.venue_type == "CEX" for l in legs):
        base_sec = 2.2
        rationale = "单所三角套利受高频做市商竞争，窗口通常维持 1~4 秒"
    elif strategy == ArbStrategyType.CEX_CEX:
        base_sec = 5.5
        rationale = "CEX 跨所套利依赖双边挂单与库存对冲，窗口约 3~10 秒"
    elif strategy == ArbStrategyType.STABLECOIN_PEG:
        base_sec = 18.0
        rationale = "稳定币跨计价脱锚套利受做市调仓周期影响，窗口约 10~30 秒"
    elif strategy == ArbStrategyType.SPOT_PERP_FUNDING:
        base_sec = 120.0
        rationale = "期现资金费率套利按 8 小时结算周期计息，窗口可持续数分钟"
    elif strategy == ArbStrategyType.CEX_DEX:
        base_sec = max(8.0, avg_block * 2.5 + 8.0)
        rationale = f"CEX-DEX 价差受链上出块间隔（~{avg_block:.1f}s）与 Gas 门槛限制，窗口相对较宽"
    elif strategy == ArbStrategyType.DEX_DEX:
        if len(unique_chains) <= 1:
            base_sec = max(3.0, avg_block * 1.5)
            rationale = f"同链 DEX-DEX 可原子化执行，窗口约为 1~2 个区块（~{avg_block:.1f}s/块）"
        else:
            base_sec = max(25.0, avg_block * 4.0 + 25.0)
            rationale = "跨链 DEX 套利受跨链桥确认与流动性再平衡延迟影响，存在桥接时滞风险"
    else:
        base_sec = 10.0
        rationale = "跨市场多跳路径，受路径复杂度与链上确认影响"

    spread_factor = 1.0 / (1.0 + max(0.0, gross_spread_bps - 30.0) / 150.0)
    min_liq = min((l.liquidity_usd for l in legs if l.liquidity_usd > 0), default=100_000.0)
    liq_factor = min(1.4, max(0.7, math.log10(max(10_000.0, min_liq)) / 5.0))

    est = round(max(0.8, base_sec * spread_factor * liq_factor), 1)
    min_w = round(max(0.5, est * 0.55), 1)
    max_w = round(est * 1.75, 1)

    urgency = ExecutionUrgency.CRITICAL if est < 5.0 else (ExecutionUrgency.FAST if est <= 20.0 else ExecutionUrgency.MODERATE)
    confidence = "HIGH" if strategy in (ArbStrategyType.CEX_CEX, ArbStrategyType.TRIANGULAR, ArbStrategyType.SPOT_PERP_FUNDING) else "MEDIUM"
    return WindowEstimate(est, min_w, max_w, urgency, confidence, rationale)


def compute_opportunity_score(
    profit: ProfitBreakdown,
    window: WindowEstimate,
    max_exec_usd: float,
    strategy: ArbStrategyType,
    risk_flags: List[str],
    regime: MarketRegime = MarketRegime.CALM,
) -> float:
    """Compute 0-100 composite score adapted to current MarketRegime."""
    if profit.net_profit_usd <= 0:
        return 0.0

    profit_pts = min(35.0, 35.0 * (1.0 - math.exp(-profit.net_profit_usd / 120.0)))
    roi_pts = min(25.0, (profit.net_roi_bps / 150.0) * 25.0)
    cap_pts = min(20.0, (math.log10(max(1_000.0, max_exec_usd)) - 3.0) / 2.0 * 20.0)
    win_pts = 20.0 if window.estimated_window_sec >= 8.0 else (14.0 if window.estimated_window_sec >= 3.0 else 8.0)

    penalty = 0.0
    if "CROSS_CHAIN_BRIDGE" in risk_flags:
        penalty += 14.0 if regime == MarketRegime.EXTREME else (10.0 if regime == MarketRegime.VOLATILE else 7.0)
    if "LOW_LIQUIDITY" in risk_flags:
        penalty += 6.0

    # Market regime strategy preference bonus
    regime_bonus = 0.0
    if regime == MarketRegime.CALM and strategy == ArbStrategyType.SPOT_PERP_FUNDING:
        regime_bonus = 5.0
    elif regime in (MarketRegime.VOLATILE, MarketRegime.EXTREME) and strategy in (ArbStrategyType.CEX_DEX, ArbStrategyType.TRIANGULAR):
        regime_bonus = 4.0
    elif strategy == ArbStrategyType.TRIANGULAR:
        regime_bonus = 2.0

    return round(max(0.0, min(100.0, profit_pts + roi_pts + cap_pts + win_pts + regime_bonus - penalty)), 2)


def evaluate_two_leg_arbitrage(
    opportunity_id: str,
    buy_quote: NormalizedQuote,
    sell_quote: NormalizedQuote,
    notional_usd: float,
    chains_config: Dict[str, Any],
    transfer_bridge_cost_usd: float = 0.0,
    regime: MarketRegime = MarketRegime.CALM,
    strategy_override: Optional[ArbStrategyType] = None,
) -> Optional[ArbitrageOpportunity]:
    if buy_quote.ask_price <= 0 or sell_quote.bid_price <= 0:
        return None

    gross_spread_bps = ((sell_quote.bid_price - buy_quote.ask_price) / buy_quote.ask_price) * 10_000.0
    if gross_spread_bps <= 0:
        return None

    # Regime-adaptive safety slippage buffer
    slip_buffer_mult = 1.0 if regime == MarketRegime.CALM else (1.25 if regime == MarketRegime.VOLATILE else 1.55)

    eff_buy_px, buy_slip_bps = buy_quote.effective_buy_price(notional_usd)
    eff_sell_px, sell_slip_bps = sell_quote.effective_sell_price(notional_usd)
    buy_slip_bps *= slip_buffer_mult
    sell_slip_bps *= slip_buffer_mult
    eff_buy_px = buy_quote.ask_price * (1.0 + buy_slip_bps / 10_000.0)
    eff_sell_px = sell_quote.bid_price * (1.0 - sell_slip_bps / 10_000.0)

    base_qty = notional_usd / eff_buy_px
    gross_revenue_at_quoted = (notional_usd / buy_quote.ask_price) * sell_quote.bid_price
    gross_profit_usd = gross_revenue_at_quoted - notional_usd
    actual_revenue_before_fees = base_qty * eff_sell_px
    slippage_cost_usd = max(0.0, gross_revenue_at_quoted - actual_revenue_before_fees)

    buy_fee_usd = notional_usd * (buy_quote.taker_fee_bps / 10_000.0)
    sell_fee_usd = actual_revenue_before_fees * (sell_quote.taker_fee_bps / 10_000.0)
    trading_fees_usd = buy_fee_usd + sell_fee_usd
    gas_cost_usd = buy_quote.gas_cost_usd + sell_quote.gas_cost_usd

    if strategy_override is not None:
        strategy = strategy_override
    elif buy_quote.venue_type == VenueType.CEX and sell_quote.venue_type == VenueType.CEX:
        strategy = ArbStrategyType.CEX_CEX
    elif buy_quote.venue_type == VenueType.DEX and sell_quote.venue_type == VenueType.DEX:
        strategy = ArbStrategyType.DEX_DEX
        if buy_quote.chain and sell_quote.chain and buy_quote.chain != sell_quote.chain and transfer_bridge_cost_usd == 0.0:
            transfer_bridge_cost_usd = 3.50
    else:
        strategy = ArbStrategyType.CEX_DEX
        if transfer_bridge_cost_usd == 0.0:
            transfer_bridge_cost_usd = 1.50

    net_profit_usd = actual_revenue_before_fees - notional_usd - trading_fees_usd - gas_cost_usd - transfer_bridge_cost_usd
    net_roi_bps = (net_profit_usd / notional_usd) * 10_000.0

    legs = [
        ArbLeg(1, buy_quote.venue_id, buy_quote.venue_name, buy_quote.venue_type.value, buy_quote.symbol, "BUY",
               buy_quote.quote_asset, buy_quote.base_asset, buy_quote.ask_price, eff_buy_px, round(buy_slip_bps, 2),
               buy_quote.taker_fee_bps, round(buy_fee_usd, 4), buy_quote.gas_cost_usd, buy_quote.chain, buy_quote.liquidity_usd),
        ArbLeg(2, sell_quote.venue_id, sell_quote.venue_name, sell_quote.venue_type.value, sell_quote.symbol, "SELL",
               sell_quote.base_asset, sell_quote.quote_asset, sell_quote.bid_price, eff_sell_px, round(sell_slip_bps, 2),
               sell_quote.taker_fee_bps, round(sell_fee_usd, 4), sell_quote.gas_cost_usd, sell_quote.chain, sell_quote.liquidity_usd),
    ]

    risk_flags: List[str] = []
    if strategy == ArbStrategyType.DEX_DEX and buy_quote.chain != sell_quote.chain:
        risk_flags.append("CROSS_CHAIN_BRIDGE")
    min_liq = min(
        buy_quote.liquidity_usd if buy_quote.liquidity_usd > 0 else notional_usd * 5,
        sell_quote.liquidity_usd if sell_quote.liquidity_usd > 0 else notional_usd * 5,
    )
    if min_liq < 100_000:
        risk_flags.append("LOW_LIQUIDITY")

    max_exec_usd = round(max(notional_usd, min_liq * 0.15), 2)
    profit = ProfitBreakdown(
        round(notional_usd, 2), round(gross_spread_bps, 2), round(gross_profit_usd, 4),
        round(trading_fees_usd, 4), round(slippage_cost_usd, 4), round(gas_cost_usd, 4),
        round(transfer_bridge_cost_usd, 4), round(net_profit_usd, 4), round(net_roi_bps, 2), round(net_roi_bps / 100.0, 4),
    )
    window = estimate_window_duration(strategy, legs, gross_spread_bps, chains_config)
    score = compute_opportunity_score(profit, window, max_exec_usd, strategy, risk_flags, regime=regime)

    return ArbitrageOpportunity(
        opportunity_id=opportunity_id,
        strategy_type=strategy,
        title=f"{buy_quote.symbol}: {buy_quote.venue_name} -> {sell_quote.venue_name}",
        path_summary=f"Buy {buy_quote.base_asset} @ {buy_quote.venue_id} -> Sell @ {sell_quote.venue_id}",
        legs=legs,
        profit=profit,
        window=window,
        max_executable_usd=max_exec_usd,
        opportunity_score=score,
        market_regime=regime,
        risk_flags=risk_flags,
    )

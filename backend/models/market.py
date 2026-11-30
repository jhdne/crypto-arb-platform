"""Normalized market data models with strict L2 depth & executable price validation."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import time
from typing import Dict, List, Optional


class VenueType(str, Enum):
    CEX = "CEX"
    DEX = "DEX"
    ORACLE = "ORACLE"


@dataclass(frozen=True)
class OrderBookLevel:
    price: float
    size: float  # Base asset quantity

    def __post_init__(self) -> None:
        if self.price <= 0 or self.size < 0:
            raise ValueError(f"Invalid orderbook level: price={self.price}, size={self.size}")


@dataclass
class NormalizedQuote:
    """Canonical quote across CEX orderbooks and DEX liquidity pools."""

    venue_id: str
    venue_name: str
    venue_type: VenueType
    symbol: str
    base_asset: str
    quote_asset: str
    bid_price: float
    ask_price: float
    bid_size: float = 0.0
    ask_size: float = 0.0
    bids: List[OrderBookLevel] = field(default_factory=list)
    asks: List[OrderBookLevel] = field(default_factory=list)
    maker_fee_bps: float = 10.0
    taker_fee_bps: float = 10.0
    chain: Optional[str] = None
    pool_address: Optional[str] = None
    dex_id: Optional[str] = None
    liquidity_usd: float = 0.0
    volume_24h_usd: float = 0.0
    gas_cost_usd: float = 0.0
    timestamp_ms: int = field(default_factory=lambda: int(time.time() * 1000))
    source_provider: str = ""
    trade_url: str = ""

    @property
    def mid_price(self) -> float:
        if self.bid_price <= 0 or self.ask_price <= 0:
            return 0.0
        return (self.bid_price + self.ask_price) / 2.0

    @property
    def spread_bps(self) -> float:
        mid = self.mid_price
        if mid <= 0:
            return 0.0
        return ((self.ask_price - self.bid_price) / mid) * 10_000.0

    def is_stale(self, now_ms: Optional[int] = None, max_age_ms: int = 15_000) -> bool:
        ref = now_ms if now_ms is not None else int(time.time() * 1000)
        return (ref - self.timestamp_ms) > max_age_ms

    def available_book_quote(self, side: str) -> float:
        """Total executable quote-asset capacity in the L2 book (or DEX TVL)."""
        levels = self.asks if side == "BUY" else self.bids
        if levels:
            return sum(lvl.price * lvl.size for lvl in levels)
        if self.venue_type == VenueType.DEX:
            return self.liquidity_usd
        return 0.0

    def has_executable_depth(
        self,
        side: str,
        notional_usd: float,
        notional_quote: Optional[float] = None,
        max_impact_bps: float = 200.0,
    ) -> bool:
        """
        Verify real executable depth exists so phantom zero-depth arbitrage is rejected.
        - CEX: requires non-empty L2 levels covering 100% of target_quote.
        - DEX: requires pool TVL >= 4x notional_usd (keeps AMM impact bounded).
        """
        if notional_usd <= 0:
            return False
        if self.venue_type == VenueType.DEX:
            if self.liquidity_usd <= 0:
                return False
            impact_bps = (notional_usd / self.liquidity_usd) * 10_000.0
            return impact_bps <= max_impact_bps and self.liquidity_usd >= notional_usd * 4.0

        levels = self.asks if side == "BUY" else self.bids
        if not levels:
            return False
        target_q = notional_quote if notional_quote is not None else notional_usd
        total_q = sum(lvl.price * lvl.size for lvl in levels)
        return total_q >= target_q * 0.99

    def effective_buy_price(
        self,
        notional_usd: float,
        notional_quote: Optional[float] = None,
    ) -> tuple[float, float]:
        """Compute depth-weighted VWAP buy price (ask side) and slippage in bps."""
        if notional_usd <= 0 or self.ask_price <= 0:
            return (self.ask_price, 0.0)

        target_quote = notional_quote if notional_quote is not None else notional_usd
        if self.asks:
            remaining_q = target_quote
            total_base = 0.0
            total_spent = 0.0
            for level in self.asks:
                level_q = level.price * level.size
                if level_q >= remaining_q:
                    qty = remaining_q / level.price
                    total_base += qty
                    total_spent += remaining_q
                    remaining_q = 0.0
                    break
                total_base += level.size
                total_spent += level_q
                remaining_q -= level_q
            if remaining_q > 0 or total_base <= 0:
                if total_base <= 0:
                    return (self.ask_price * 1.05, 500.0)
                worst_px = self.asks[-1].price * 1.05
                total_base += remaining_q / worst_px
                total_spent += remaining_q
            avg_px = total_spent / total_base
            slip_bps = max(0.0, ((avg_px - self.ask_price) / self.ask_price) * 10_000.0)
            return (avg_px, slip_bps)

        if self.venue_type == VenueType.DEX and self.liquidity_usd > 0:
            impact_ratio = min(0.50, notional_usd / self.liquidity_usd)
            eff_px = self.ask_price * (1.0 + impact_ratio)
            return (eff_px, impact_ratio * 10_000.0)

        return (self.ask_price * 1.05, 500.0)

    def effective_sell_price(
        self,
        notional_usd: float,
        notional_quote: Optional[float] = None,
    ) -> tuple[float, float]:
        """Compute depth-weighted VWAP sell price (bid side) and slippage in bps."""
        if notional_usd <= 0 or self.bid_price <= 0:
            return (self.bid_price, 0.0)

        target_quote = notional_quote if notional_quote is not None else notional_usd
        if self.bids:
            remaining_q = target_quote
            total_base = 0.0
            total_received = 0.0
            for level in self.bids:
                level_q = level.price * level.size
                if level_q >= remaining_q:
                    qty = remaining_q / level.price
                    total_base += qty
                    total_received += remaining_q
                    remaining_q = 0.0
                    break
                total_base += level.size
                total_received += level_q
                remaining_q -= level_q
            if remaining_q > 0 or total_base <= 0:
                if total_base <= 0:
                    return (self.bid_price * 0.95, 500.0)
                worst_px = self.bids[-1].price * 0.95
                total_base += remaining_q / worst_px
                total_received += remaining_q
            avg_px = total_received / total_base
            slip_bps = max(0.0, ((self.bid_price - avg_px) / self.bid_price) * 10_000.0)
            return (avg_px, slip_bps)

        if self.venue_type == VenueType.DEX and self.liquidity_usd > 0:
            impact_ratio = min(0.50, notional_usd / self.liquidity_usd)
            eff_px = self.bid_price * (1.0 - impact_ratio)
            return (eff_px, impact_ratio * 10_000.0)

        return (self.bid_price * 0.95, 500.0)


@dataclass
class DataSourceHealth:
    source_id: str
    healthy: bool
    latency_ms: float
    last_updated_ms: int
    quotes_count: int = 0
    error_message: Optional[str] = None
    consecutive_failures: int = 0


@dataclass
class MarketMatrix:
    quotes_by_symbol: Dict[str, List[NormalizedQuote]] = field(default_factory=dict)
    health_by_source: Dict[str, DataSourceHealth] = field(default_factory=dict)
    captured_at_ms: int = field(default_factory=lambda: int(time.time() * 1000))

    def add_quote(self, quote: NormalizedQuote) -> None:
        self.quotes_by_symbol.setdefault(quote.symbol, []).append(quote)

    def all_symbols(self) -> List[str]:
        return sorted(self.quotes_by_symbol.keys())

    def total_quotes(self) -> int:
        return sum(len(v) for v in self.quotes_by_symbol.values())

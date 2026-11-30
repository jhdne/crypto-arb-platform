"""Normalized market data models for CEX and DEX venues."""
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

    venue_id: str                # e.g., "binance", "okx", "uniswap_v3@ethereum"
    venue_name: str
    venue_type: VenueType
    symbol: str                  # Canonical pair e.g., "BTC/USDT"
    base_asset: str              # e.g., "BTC"
    quote_asset: str             # e.g., "USDT"
    bid_price: float             # Best executable sell price
    ask_price: float             # Best executable buy price
    bid_size: float = 0.0
    ask_size: float = 0.0
    bids: List[OrderBookLevel] = field(default_factory=list)
    asks: List[OrderBookLevel] = field(default_factory=list)
    maker_fee_bps: float = 10.0
    taker_fee_bps: float = 10.0
    chain: Optional[str] = None          # For DEX: "ethereum", "arbitrum", "solana", etc.
    pool_address: Optional[str] = None   # For DEX pool address
    dex_id: Optional[str] = None         # e.g., "uniswap", "raydium", "pancakeswap"
    liquidity_usd: float = 0.0           # Pool TVL for DEX, top-book depth USD for CEX
    volume_24h_usd: float = 0.0
    gas_cost_usd: float = 0.0
    timestamp_ms: int = field(default_factory=lambda: int(time.time() * 1000))
    source_provider: str = ""            # e.g., "binance_rest", "dexscreener", "geckoterminal"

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

    def effective_buy_price(
        self,
        notional_usd: float,
        notional_quote: Optional[float] = None,
    ) -> tuple[float, float]:
        """
        Compute depth-aware effective buy price (ask side) and estimated slippage in bps.
        `notional_quote` is the spend in quote_asset units for L2 orderbooks (defaults to notional_usd).
        """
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
                    return (self.ask_price * 1.02, 200.0)
                worst_px = self.asks[-1].price * 1.02
                total_base += remaining_q / worst_px
                total_spent += remaining_q
            avg_px = total_spent / total_base
            slip_bps = max(0.0, ((avg_px - self.ask_price) / self.ask_price) * 10_000.0)
            return (avg_px, slip_bps)

        if self.venue_type == VenueType.DEX and self.liquidity_usd > 0:
            impact_ratio = min(0.50, notional_usd / self.liquidity_usd)
            eff_px = self.ask_price * (1.0 + impact_ratio)
            return (eff_px, impact_ratio * 10_000.0)

        return (self.ask_price, 0.0)

    def effective_sell_price(
        self,
        notional_usd: float,
        notional_quote: Optional[float] = None,
    ) -> tuple[float, float]:
        """Compute depth-aware effective sell price (bid side) and slippage in bps."""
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
                    return (self.bid_price * 0.98, 200.0)
                worst_px = self.bids[-1].price * 0.98
                total_base += remaining_q / worst_px
                total_received += remaining_q
            avg_px = total_received / total_base
            slip_bps = max(0.0, ((self.bid_price - avg_px) / self.bid_price) * 10_000.0)
            return (avg_px, slip_bps)

        if self.venue_type == VenueType.DEX and self.liquidity_usd > 0:
            impact_ratio = min(0.50, notional_usd / self.liquidity_usd)
            eff_px = self.bid_price * (1.0 - impact_ratio)
            return (eff_px, impact_ratio * 10_000.0)

        return (self.bid_price, 0.0)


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
    """Unified multi-venue market snapshot indexed by canonical symbol."""

    quotes_by_symbol: Dict[str, List[NormalizedQuote]] = field(default_factory=dict)
    health_by_source: Dict[str, DataSourceHealth] = field(default_factory=dict)
    captured_at_ms: int = field(default_factory=lambda: int(time.time() * 1000))

    def add_quote(self, quote: NormalizedQuote) -> None:
        self.quotes_by_symbol.setdefault(quote.symbol, []).append(quote)

    def all_symbols(self) -> List[str]:
        return sorted(self.quotes_by_symbol.keys())

    def total_quotes(self) -> int:
        return sum(len(v) for v in self.quotes_by_symbol.values())

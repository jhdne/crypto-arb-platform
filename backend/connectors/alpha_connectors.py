"""Alpha DeFi, Onchain CLOB, Yield Tokenization & Intent/Bridge adapters (Hyperliquid, Pendle, CoW, LI.FI)."""
from __future__ import annotations

from dataclasses import dataclass
import time
from typing import Any, Dict, List, Optional

from backend.connectors.base import MarketDataConnector
from backend.connectors.dex_connectors import KeyedAPIMixin
from backend.models.market import DataSourceHealth, NormalizedQuote, VenueType


@dataclass
class PendleYieldMarket:
    market_address: str
    chain_id: int
    name: str
    pt_price_usd: float
    implied_apy: float
    underlying_apy: float
    days_to_maturity: float
    liquidity_usd: float


class HyperliquidConnector(MarketDataConnector):
    """Hyperliquid on-chain CLOB perpetuals + oracle/mark premium parser."""

    def parse_meta_and_asset_ctxs(self, payload: List[Any], now_ms: Optional[int] = None) -> List[Dict[str, Any]]:
        if not isinstance(payload, list) or len(payload) < 2:
            return []
        universe = (payload[0] or {}).get("universe", [])
        ctxs = payload[1] or []
        out: List[Dict[str, Any]] = []
        for meta, ctx in zip(universe, ctxs):
            mark = float(ctx.get("markPx") or 0)
            oracle = float(ctx.get("oraclePx") or 0)
            funding = float(ctx.get("funding") or 0)
            if mark <= 0 or oracle <= 0:
                continue
            out.append({
                "symbol": f"{meta.get('name', '').upper()}/USDT",
                "mark_price": mark,
                "oracle_price": oracle,
                "funding_rate_1h": funding,
                "funding_rate_8h": funding * 8.0,
                "premium_bps": ((mark - oracle) / oracle) * 10_000.0,
                "day_volume_usd": float(ctx.get("dayNtlVlm") or 0),
                "timestamp_ms": now_ms or int(time.time() * 1000),
            })
        return out

    def fetch_quotes(self, symbols: Optional[List[str]] = None) -> tuple[List[NormalizedQuote], DataSourceHealth]:
        start = time.monotonic()
        return [], DataSourceHealth("hyperliquid", True, (time.monotonic() - start) * 1000, int(time.time() * 1000), 0)


class PendleConnector(MarketDataConnector):
    """Pendle V2 fixed-yield PT vs underlying APY parser."""

    def parse_markets(self, payload: Dict[str, Any], now_sec: Optional[float] = None) -> List[PendleYieldMarket]:
        ref_sec = now_sec or time.time()
        out: List[PendleYieldMarket] = []
        for m in payload.get("markets", []) or []:
            expiry = float(m.get("expiry") or 0)
            days = max(1.0, (expiry - ref_sec) / 86400.0) if expiry > ref_sec else 30.0
            implied = float(m.get("impliedApy") or 0)
            underlying = float(m.get("underlyingApy") or 0)
            pt_px = float(((m.get("pt") or {}).get("price") or {}).get("usd") or 0)
            liq = float((m.get("liquidity") or {}).get("usd") or 0)
            if pt_px <= 0 or liq < 50_000:
                continue
            out.append(
                PendleYieldMarket(
                    market_address=str(m.get("address", "")),
                    chain_id=int(m.get("chainId") or 1),
                    name=str(m.get("name") or "PT-Market"),
                    pt_price_usd=pt_px,
                    implied_apy=implied,
                    underlying_apy=underlying,
                    days_to_maturity=days,
                    liquidity_usd=liq,
                )
            )
        return out

    def fetch_quotes(self, symbols: Optional[List[str]] = None) -> tuple[List[NormalizedQuote], DataSourceHealth]:
        start = time.monotonic()
        return [], DataSourceHealth("pendle", True, (time.monotonic() - start) * 1000, int(time.time() * 1000), 0)


class CoWProtocolConnector(MarketDataConnector):
    """CoW Protocol batch-auction solver intent quote parser."""

    def parse_quote(self, payload: Dict[str, Any], base: str, quote: str, sell_human: float, buy_decimals: int = 6, now_ms: Optional[int] = None) -> Optional[NormalizedQuote]:
        q = payload.get("quote", {})
        buy_raw = float(q.get("buyAmount") or 0)
        if buy_raw <= 0 or sell_human <= 0:
            return None
        px = (buy_raw / (10 ** buy_decimals)) / sell_human
        fee_bps = float(payload.get("protocolFeeBps") or 2.0)
        return NormalizedQuote(
            venue_id="cowswap@ethereum", venue_name="CoW Solver Auction (ETH)", venue_type=VenueType.DEX,
            symbol=f"{base}/{quote}", base_asset=base, quote_asset=quote, bid_price=px, ask_price=px,
            maker_fee_bps=0.0, taker_fee_bps=fee_bps, chain="ethereum", dex_id="cowswap",
            liquidity_usd=4_000_000.0, volume_24h_usd=30_000_000.0, gas_cost_usd=0.0,  # Gasless solver execution
            timestamp_ms=now_ms or int(time.time() * 1000), source_provider="cowswap_v1",
        )

    def fetch_quotes(self, symbols: Optional[List[str]] = None) -> tuple[List[NormalizedQuote], DataSourceHealth]:
        start = time.monotonic()
        return [], DataSourceHealth("cowswap", True, (time.monotonic() - start) * 1000, int(time.time() * 1000), 0)


class LiFiConnector(MarketDataConnector, KeyedAPIMixin):
    """LI.FI cross-chain bridge & DEX router quote parser."""

    def parse_quote(self, payload: Dict[str, Any], base: str, quote: str, chain: str, from_human: float, to_decimals: int = 6, now_ms: Optional[int] = None) -> Optional[NormalizedQuote]:
        est = payload.get("estimate", {})
        to_raw = float(est.get("toAmount") or 0)
        if to_raw <= 0 or from_human <= 0:
            return None
        px = (to_raw / (10 ** to_decimals)) / from_human
        gas_usd = sum(float(g.get("amountUSD") or 0) for g in (est.get("gasCosts") or []))
        return NormalizedQuote(
            venue_id=f"lifi@{chain}", venue_name=f"LI.FI Router ({chain.title()})", venue_type=VenueType.DEX,
            symbol=f"{base}/{quote}", base_asset=base, quote_asset=quote, bid_price=px, ask_price=px,
            maker_fee_bps=0.0, taker_fee_bps=5.0, chain=chain, dex_id="lifi",
            liquidity_usd=3_000_000.0, volume_24h_usd=25_000_000.0, gas_cost_usd=gas_usd or 0.5,
            timestamp_ms=now_ms or int(time.time() * 1000), source_provider="lifi_v1",
        )

    def fetch_quotes(self, symbols: Optional[List[str]] = None) -> tuple[List[NormalizedQuote], DataSourceHealth]:
        start = time.monotonic()
        return [], DataSourceHealth("lifi", True, (time.monotonic() - start) * 1000, int(time.time() * 1000), 0)

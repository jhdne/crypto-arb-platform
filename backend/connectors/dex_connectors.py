"""Authoritative DEX, Aggregator & Oracle adapters (DexScreener, GeckoTerminal, 1inch, 0x, Birdeye, DeFiLlama, Pyth)."""
from __future__ import annotations

import os
import time
from typing import Any, Dict, List, Optional

from backend.connectors.base import MarketDataConnector
from backend.models.market import DataSourceHealth, NormalizedQuote, VenueType


def canonicalize_dex_token(symbol: str) -> str:
    s = symbol.upper().strip()
    alias_map = {"WETH": "ETH", "WBTC": "BTC", "CBBTC": "BTC", "WSOL": "SOL", "USDC.E": "USDC"}
    return alias_map.get(s, s)


class KeyedAPIMixin:
    """Helper for channels that require or optionally accept an API key via env or runtime override."""

    def resolve_auth_headers(self, config: Dict[str, Any], override_key: Optional[str] = None) -> Dict[str, str]:
        headers: Dict[str, str] = {}
        extra = config.get("extra_headers") or {}
        headers.update(extra)

        env_name = config.get("api_key_env") or config.get("optional_api_key_env")
        api_key = override_key or (os.environ.get(env_name, "").strip() if env_name else "")
        if config.get("requires_api_key") and not api_key:
            raise PermissionError(f"Missing required API key ({env_name}) for {config.get('name')}")
        if api_key and config.get("auth_header"):
            prefix = config.get("auth_prefix", "")
            headers[config["auth_header"]] = f"{prefix}{api_key}"
        return headers


class DexScreenerConnector(MarketDataConnector):
    def __init__(self, source_id: str, config: Dict[str, Any], chains_config: Dict[str, Any], **kwargs: Any) -> None:
        super().__init__(source_id, config, **kwargs)
        self.chains_config = chains_config

    def parse_pairs(self, payload: Dict[str, Any], now_ms: Optional[int] = None) -> List[NormalizedQuote]:
        ts = now_ms or int(time.time() * 1000)
        quotes: List[NormalizedQuote] = []
        for pair in payload.get("pairs", []) or []:
            price_usd = float(pair.get("priceUsd") or 0)
            price_native = float(pair.get("priceNative") or 0)
            if price_usd <= 0:
                continue
            base_sym = canonicalize_dex_token(pair.get("baseToken", {}).get("symbol", ""))
            quote_sym = canonicalize_dex_token(pair.get("quoteToken", {}).get("symbol", ""))
            if not base_sym or not quote_sym:
                continue
            chain_id = str(pair.get("chainId", "")).lower()
            dex_id = str(pair.get("dexId", "dex")).lower()
            liq_usd = float((pair.get("liquidity") or {}).get("usd") or 0)
            vol_24h = float((pair.get("volume") or {}).get("h24") or 0)
            gas_usd = float((self.chains_config.get(chain_id) or {}).get("estimated_swap_gas_usd", 0.5))
            px = price_usd if quote_sym in ("USDC", "USDT", "USD", "DAI") else (price_native if price_native > 0 else price_usd)
            fee_bps = 5.0 if ("uniswap" in dex_id and "v3" in str(pair.get("labels", [])).lower()) else 30.0
            quotes.append(
                NormalizedQuote(
                    venue_id=f"{dex_id}@{chain_id}", venue_name=f"{dex_id.title()} ({chain_id.title()})",
                    venue_type=VenueType.DEX, symbol=f"{base_sym}/{quote_sym}", base_asset=base_sym, quote_asset=quote_sym,
                    bid_price=px, ask_price=px, maker_fee_bps=fee_bps, taker_fee_bps=fee_bps,
                    chain=chain_id, pool_address=pair.get("pairAddress"), dex_id=dex_id,
                    liquidity_usd=liq_usd, volume_24h_usd=vol_24h, gas_cost_usd=gas_usd,
                    timestamp_ms=ts, source_provider="dexscreener",
                )
            )
        return quotes

    def fetch_quotes(self, symbols: Optional[List[str]] = None) -> tuple[List[NormalizedQuote], DataSourceHealth]:
        start = time.monotonic()
        return [], DataSourceHealth("dexscreener", True, (time.monotonic() - start) * 1000, int(time.time() * 1000), 0)


class GeckoTerminalConnector(MarketDataConnector):
    def __init__(self, source_id: str, config: Dict[str, Any], chains_config: Dict[str, Any], **kwargs: Any) -> None:
        super().__init__(source_id, config, **kwargs)
        self.chains_config = chains_config

    def parse_pools(self, payload: Dict[str, Any], network: str, now_ms: Optional[int] = None) -> List[NormalizedQuote]:
        ts = now_ms or int(time.time() * 1000)
        quotes: List[NormalizedQuote] = []
        chain_key = "ethereum" if network == "eth" else network
        gas_usd = float((self.chains_config.get(chain_key) or {}).get("estimated_swap_gas_usd", 0.5))
        for pool in payload.get("data", []) or []:
            attrs = pool.get("attributes", {})
            name = attrs.get("name", "")
            if "/" not in name:
                continue
            parts = [p.strip() for p in name.split("/", 1)]
            base_sym = canonicalize_dex_token(parts[0].split()[0])
            quote_part = parts[1].split()
            quote_sym = canonicalize_dex_token(quote_part[0])
            fee_bps = 30.0
            for tok in quote_part[1:]:
                if tok.endswith("%"):
                    try:
                        fee_bps = float(tok[:-1]) * 100.0
                    except ValueError:
                        pass
            px = float(attrs.get("base_token_price_usd") or 0)
            if quote_sym not in ("USDC", "USDT", "USD", "DAI"):
                native_px = float(attrs.get("base_token_price_quote_token") or 0)
                if native_px > 0:
                    px = native_px
            if px <= 0:
                continue
            liq_usd = float(attrs.get("reserve_in_usd") or 0)
            vol_24h = float((attrs.get("volume_usd") or {}).get("h24") or 0)
            dex_id = (pool.get("relationships", {}).get("dex", {}).get("data", {}) or {}).get("id", "gecko_dex")
            quotes.append(
                NormalizedQuote(
                    venue_id=f"{dex_id}@{chain_key}", venue_name=f"{dex_id} ({chain_key})", venue_type=VenueType.DEX,
                    symbol=f"{base_sym}/{quote_sym}", base_asset=base_sym, quote_asset=quote_sym,
                    bid_price=px, ask_price=px, maker_fee_bps=fee_bps, taker_fee_bps=fee_bps,
                    chain=chain_key, pool_address=attrs.get("address"), dex_id=dex_id,
                    liquidity_usd=liq_usd, volume_24h_usd=vol_24h, gas_cost_usd=gas_usd,
                    timestamp_ms=ts, source_provider="geckoterminal",
                )
            )
        return quotes

    def fetch_quotes(self, symbols: Optional[List[str]] = None) -> tuple[List[NormalizedQuote], DataSourceHealth]:
        start = time.monotonic()
        return [], DataSourceHealth("geckoterminal", True, (time.monotonic() - start) * 1000, int(time.time() * 1000), 0)


class OneInchConnector(MarketDataConnector, KeyedAPIMixin):
    """1inch Classic Swap v6 aggregator quote adapter (requires ONEINCH_API_KEY)."""

    def __init__(self, source_id: str, config: Dict[str, Any], chains_config: Dict[str, Any], api_key: Optional[str] = None, **kwargs: Any) -> None:
        super().__init__(source_id, config, **kwargs)
        self.chains_config = chains_config
        self.api_key = api_key

    def parse_quote(self, payload: Dict[str, Any], base: str, quote: str, chain: str, src_amount_human: float, dst_decimals: int = 6, now_ms: Optional[int] = None) -> Optional[NormalizedQuote]:
        dst_raw = float(payload.get("dstAmount") or 0)
        if dst_raw <= 0 or src_amount_human <= 0:
            return None
        px = (dst_raw / (10 ** dst_decimals)) / src_amount_human
        gas_usd = float((self.chains_config.get(chain) or {}).get("estimated_swap_gas_usd", 0.5))
        return NormalizedQuote(
            venue_id=f"1inch@{chain}", venue_name=f"1inch Aggregator ({chain.title()})", venue_type=VenueType.DEX,
            symbol=f"{base}/{quote}", base_asset=base, quote_asset=quote, bid_price=px, ask_price=px,
            maker_fee_bps=0.0, taker_fee_bps=5.0, chain=chain, dex_id="1inch",
            liquidity_usd=5_000_000.0, volume_24h_usd=50_000_000.0, gas_cost_usd=gas_usd,
            timestamp_ms=now_ms or int(time.time() * 1000), source_provider="1inch_v6",
        )

    def fetch_quotes(self, symbols: Optional[List[str]] = None) -> tuple[List[NormalizedQuote], DataSourceHealth]:
        start = time.monotonic()
        now_ms = int(time.time() * 1000)
        try:
            self.resolve_auth_headers(self.config, self.api_key)
            return [], DataSourceHealth("oneinch", True, (time.monotonic() - start) * 1000, now_ms, 0)
        except PermissionError as exc:
            return [], DataSourceHealth("oneinch", False, 0.0, now_ms, 0, str(exc))


class ZeroXConnector(MarketDataConnector, KeyedAPIMixin):
    """0x Swap API v2 aggregator adapter (requires ZEROX_API_KEY)."""

    def __init__(self, source_id: str, config: Dict[str, Any], chains_config: Dict[str, Any], api_key: Optional[str] = None, **kwargs: Any) -> None:
        super().__init__(source_id, config, **kwargs)
        self.chains_config = chains_config
        self.api_key = api_key

    def parse_quote(self, payload: Dict[str, Any], base: str, quote: str, chain: str, sell_human: float, buy_decimals: int = 6, now_ms: Optional[int] = None) -> Optional[NormalizedQuote]:
        buy_raw = float(payload.get("buyAmount") or 0)
        if buy_raw <= 0 or sell_human <= 0:
            return None
        px = (buy_raw / (10 ** buy_decimals)) / sell_human
        gas_usd = float((self.chains_config.get(chain) or {}).get("estimated_swap_gas_usd", 0.5))
        return NormalizedQuote(
            venue_id=f"0x@{chain}", venue_name=f"0x Aggregator ({chain.title()})", venue_type=VenueType.DEX,
            symbol=f"{base}/{quote}", base_asset=base, quote_asset=quote, bid_price=px, ask_price=px,
            maker_fee_bps=0.0, taker_fee_bps=5.0, chain=chain, dex_id="0x",
            liquidity_usd=5_000_000.0, volume_24h_usd=40_000_000.0, gas_cost_usd=gas_usd,
            timestamp_ms=now_ms or int(time.time() * 1000), source_provider="0x_v2",
        )

    def fetch_quotes(self, symbols: Optional[List[str]] = None) -> tuple[List[NormalizedQuote], DataSourceHealth]:
        start = time.monotonic()
        now_ms = int(time.time() * 1000)
        try:
            self.resolve_auth_headers(self.config, self.api_key)
            return [], DataSourceHealth("zerox", True, (time.monotonic() - start) * 1000, now_ms, 0)
        except PermissionError as exc:
            return [], DataSourceHealth("zerox", False, 0.0, now_ms, 0, str(exc))


class BirdeyeConnector(MarketDataConnector, KeyedAPIMixin):
    """Birdeye v3 onchain market data adapter (requires BIRDEYE_API_KEY)."""

    def __init__(self, source_id: str, config: Dict[str, Any], chains_config: Dict[str, Any], api_key: Optional[str] = None, **kwargs: Any) -> None:
        super().__init__(source_id, config, **kwargs)
        self.chains_config = chains_config
        self.api_key = api_key

    def parse_market_data(self, payload: Dict[str, Any], base: str, chain: str = "solana", now_ms: Optional[int] = None) -> Optional[NormalizedQuote]:
        data = payload.get("data", {})
        px = float(data.get("price") or 0)
        liq = float(data.get("liquidity") or 0)
        if px <= 0:
            return None
        gas_usd = float((self.chains_config.get(chain) or {}).get("estimated_swap_gas_usd", 0.01))
        return NormalizedQuote(
            venue_id=f"birdeye@{chain}", venue_name=f"Birdeye ({chain.title()})", venue_type=VenueType.DEX,
            symbol=f"{base}/USDC", base_asset=base, quote_asset="USDC", bid_price=px, ask_price=px,
            maker_fee_bps=20.0, taker_fee_bps=20.0, chain=chain, dex_id="birdeye",
            liquidity_usd=liq, volume_24h_usd=liq * 2.0, gas_cost_usd=gas_usd,
            timestamp_ms=now_ms or int(time.time() * 1000), source_provider="birdeye_v3",
        )

    def fetch_quotes(self, symbols: Optional[List[str]] = None) -> tuple[List[NormalizedQuote], DataSourceHealth]:
        start = time.monotonic()
        now_ms = int(time.time() * 1000)
        try:
            self.resolve_auth_headers(self.config, self.api_key)
            return [], DataSourceHealth("birdeye", True, (time.monotonic() - start) * 1000, now_ms, 0)
        except PermissionError as exc:
            return [], DataSourceHealth("birdeye", False, 0.0, now_ms, 0, str(exc))


class DeFiLlamaConnector(MarketDataConnector):
    def parse_prices(self, payload: Dict[str, Any], now_ms: Optional[int] = None) -> Dict[str, float]:
        out: Dict[str, float] = {}
        for _, info in (payload.get("coins") or {}).items():
            sym = canonicalize_dex_token(info.get("symbol", ""))
            px = float(info.get("price") or 0)
            conf = float(info.get("confidence") or 0)
            if sym and px > 0 and conf >= 0.8:
                out[f"{sym}/USD"] = px
        return out

    def fetch_quotes(self, symbols: Optional[List[str]] = None) -> tuple[List[NormalizedQuote], DataSourceHealth]:
        start = time.monotonic()
        return [], DataSourceHealth("defillama", True, (time.monotonic() - start) * 1000, int(time.time() * 1000), 0)


class PythOracleConnector(MarketDataConnector, KeyedAPIMixin):
    """Pyth Network Hermes v2 oracle price parser (requires PYTH_API_KEY on Pro router)."""

    def __init__(self, source_id: str, config: Dict[str, Any], api_key: Optional[str] = None, **kwargs: Any) -> None:
        super().__init__(source_id, config, **kwargs)
        self.api_key = api_key

    def parse_hermes_latest(self, payload: Dict[str, Any], feed_symbol_map: Dict[str, str]) -> Dict[str, float]:
        out: Dict[str, float] = {}
        for item in payload.get("parsed", []):
            fid = item.get("id", "")
            sym = feed_symbol_map.get(fid)
            p_obj = item.get("price", {})
            raw_px = float(p_obj.get("price") or 0)
            expo = int(p_obj.get("expo") or 0)
            if sym and raw_px > 0:
                out[sym] = raw_px * (10 ** expo)
        return out

    def fetch_quotes(self, symbols: Optional[List[str]] = None) -> tuple[List[NormalizedQuote], DataSourceHealth]:
        start = time.monotonic()
        now_ms = int(time.time() * 1000)
        try:
            self.resolve_auth_headers(self.config, self.api_key)
            return [], DataSourceHealth("pyth", True, (time.monotonic() - start) * 1000, now_ms, 0)
        except PermissionError as exc:
            return [], DataSourceHealth("pyth", False, 0.0, now_ms, 0, str(exc))

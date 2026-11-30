"""Authoritative CEX REST adapters & normalizers (Binance, OKX, Bybit, Coinbase, Kraken, Gate.io, KuCoin, Bitget)."""
from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

from backend.connectors.base import MarketDataConnector
from backend.models.market import DataSourceHealth, NormalizedQuote, OrderBookLevel, VenueType

STABLE_QUOTES = ("USDT", "USDC", "USD", "EUR", "BTC", "ETH")


def normalize_cex_symbol(raw_symbol: str) -> tuple[str, str, str]:
    """Convert exchange-specific symbol (e.g. BTCUSDT, BTC_USDT, BTC-USDT, XXBTZUSD) to (BTC/USDT, BTC, USDT)."""
    sym = raw_symbol.upper().strip().replace("_", "-")
    kraken_map = {"XXBT": "BTC", "XBT": "BTC", "XETH": "ETH", "ZUSD": "USD", "ZEUR": "EUR", "XXDG": "DOGE", "XDG": "DOGE"}
    for k, v in kraken_map.items():
        if sym.startswith(k):
            sym = v + sym[len(k):]
        if sym.endswith(k):
            sym = sym[:-len(k)] + v

    if "-" in sym:
        parts = sym.split("-", 1)
        return f"{parts[0]}/{parts[1]}", parts[0], parts[1]
    if "/" in sym:
        parts = sym.split("/", 1)
        return sym, parts[0], parts[1]

    for q in STABLE_QUOTES:
        if sym.endswith(q) and len(sym) > len(q):
            base = sym[:-len(q)]
            return f"{base}/{q}", base, q
    return sym, sym, ""


class BinanceConnector(MarketDataConnector):
    def parse_book_tickers(self, payload: List[Dict[str, Any]], now_ms: Optional[int] = None) -> List[NormalizedQuote]:
        ts = now_ms or int(time.time() * 1000)
        fees = self.config.get("fees", {})
        quotes: List[NormalizedQuote] = []
        for item in payload:
            bid = float(item.get("bidPrice") or 0)
            ask = float(item.get("askPrice") or 0)
            if bid <= 0 or ask <= 0 or bid > ask:
                continue
            canonical, base, quote_ccy = normalize_cex_symbol(item["symbol"])
            if not quote_ccy:
                continue
            bid_qty = float(item.get("bidQty") or 0)
            ask_qty = float(item.get("askQty") or 0)
            quotes.append(
                NormalizedQuote(
                    venue_id="binance", venue_name=self.config.get("name", "Binance Spot"), venue_type=VenueType.CEX,
                    symbol=canonical, base_asset=base, quote_asset=quote_ccy, bid_price=bid, ask_price=ask,
                    bid_size=bid_qty, ask_size=ask_qty,
                    bids=[OrderBookLevel(bid, bid_qty)] if bid_qty > 0 else [],
                    asks=[OrderBookLevel(ask, ask_qty)] if ask_qty > 0 else [],
                    maker_fee_bps=float(fees.get("maker_bps", 10.0)), taker_fee_bps=float(fees.get("taker_bps", 10.0)),
                    liquidity_usd=(bid * bid_qty + ask * ask_qty), timestamp_ms=ts, source_provider="binance_bookTicker",
                )
            )
        return quotes

    def fetch_quotes(self, symbols: Optional[List[str]] = None) -> tuple[List[NormalizedQuote], DataSourceHealth]:
        start = time.monotonic()
        now_ms = int(time.time() * 1000)
        try:
            url = f"{self.config['rest_base_url']}{self.config['endpoints']['book_ticker']}"
            data = self._http_get_json(url)
            quotes = self.parse_book_tickers(data if isinstance(data, list) else [data], now_ms=now_ms)
            if symbols:
                allowed = set(symbols)
                quotes = [q for q in quotes if q.symbol in allowed]
            return quotes, DataSourceHealth("binance", True, (time.monotonic() - start) * 1000, now_ms, len(quotes))
        except Exception as exc:
            return [], DataSourceHealth("binance", False, (time.monotonic() - start) * 1000, now_ms, 0, str(exc), self._consecutive_failures)


class OKXConnector(MarketDataConnector):
    def parse_tickers(self, payload: Dict[str, Any], now_ms: Optional[int] = None) -> List[NormalizedQuote]:
        ts_fallback = now_ms or int(time.time() * 1000)
        fees = self.config.get("fees", {})
        quotes: List[NormalizedQuote] = []
        for item in payload.get("data", []):
            bid = float(item.get("bidPx") or 0)
            ask = float(item.get("askPx") or 0)
            if bid <= 0 or ask <= 0 or bid > ask:
                continue
            canonical, base, quote_ccy = normalize_cex_symbol(item["instId"])
            bid_sz = float(item.get("bidSz") or 0)
            ask_sz = float(item.get("askSz") or 0)
            quotes.append(
                NormalizedQuote(
                    venue_id="okx", venue_name=self.config.get("name", "OKX Spot"), venue_type=VenueType.CEX,
                    symbol=canonical, base_asset=base, quote_asset=quote_ccy, bid_price=bid, ask_price=ask,
                    bid_size=bid_sz, ask_size=ask_sz,
                    bids=[OrderBookLevel(bid, bid_sz)] if bid_sz > 0 else [],
                    asks=[OrderBookLevel(ask, ask_sz)] if ask_sz > 0 else [],
                    maker_fee_bps=float(fees.get("maker_bps", 8.0)), taker_fee_bps=float(fees.get("taker_bps", 10.0)),
                    liquidity_usd=(bid * bid_sz + ask * ask_sz), volume_24h_usd=float(item.get("volCcy24h") or 0),
                    timestamp_ms=int(item.get("ts") or ts_fallback), source_provider="okx_v5_tickers",
                )
            )
        return quotes

    def fetch_quotes(self, symbols: Optional[List[str]] = None) -> tuple[List[NormalizedQuote], DataSourceHealth]:
        start = time.monotonic()
        now_ms = int(time.time() * 1000)
        try:
            url = f"{self.config['rest_base_url']}{self.config['endpoints']['tickers']}?instType=SPOT"
            data = self._http_get_json(url)
            quotes = self.parse_tickers(data, now_ms=now_ms)
            if symbols:
                quotes = [q for q in quotes if q.symbol in set(symbols)]
            return quotes, DataSourceHealth("okx", True, (time.monotonic() - start) * 1000, now_ms, len(quotes))
        except Exception as exc:
            return [], DataSourceHealth("okx", False, (time.monotonic() - start) * 1000, now_ms, 0, str(exc), self._consecutive_failures)


class BybitConnector(MarketDataConnector):
    def parse_tickers(self, payload: Dict[str, Any], now_ms: Optional[int] = None) -> List[NormalizedQuote]:
        ts = int(payload.get("time") or now_ms or int(time.time() * 1000))
        fees = self.config.get("fees", {})
        quotes: List[NormalizedQuote] = []
        for item in payload.get("result", {}).get("list", []):
            bid = float(item.get("bid1Price") or 0)
            ask = float(item.get("ask1Price") or 0)
            if bid <= 0 or ask <= 0 or bid > ask:
                continue
            canonical, base, quote_ccy = normalize_cex_symbol(item["symbol"])
            if not quote_ccy:
                continue
            bid_sz = float(item.get("bid1Size") or 0)
            ask_sz = float(item.get("ask1Size") or 0)
            quotes.append(
                NormalizedQuote(
                    venue_id="bybit", venue_name=self.config.get("name", "Bybit Spot"), venue_type=VenueType.CEX,
                    symbol=canonical, base_asset=base, quote_asset=quote_ccy, bid_price=bid, ask_price=ask,
                    bid_size=bid_sz, ask_size=ask_sz,
                    bids=[OrderBookLevel(bid, bid_sz)] if bid_sz > 0 else [],
                    asks=[OrderBookLevel(ask, ask_sz)] if ask_sz > 0 else [],
                    maker_fee_bps=float(fees.get("maker_bps", 10.0)), taker_fee_bps=float(fees.get("taker_bps", 10.0)),
                    liquidity_usd=(bid * bid_sz + ask * ask_sz), volume_24h_usd=float(item.get("turnover24h") or 0),
                    timestamp_ms=ts, source_provider="bybit_v5_tickers",
                )
            )
        return quotes

    def fetch_quotes(self, symbols: Optional[List[str]] = None) -> tuple[List[NormalizedQuote], DataSourceHealth]:
        start = time.monotonic()
        now_ms = int(time.time() * 1000)
        try:
            url = f"{self.config['rest_base_url']}{self.config['endpoints']['tickers']}?category=spot"
            data = self._http_get_json(url)
            quotes = self.parse_tickers(data, now_ms=now_ms)
            if symbols:
                quotes = [q for q in quotes if q.symbol in set(symbols)]
            return quotes, DataSourceHealth("bybit", True, (time.monotonic() - start) * 1000, now_ms, len(quotes))
        except Exception as exc:
            return [], DataSourceHealth("bybit", False, (time.monotonic() - start) * 1000, now_ms, 0, str(exc), self._consecutive_failures)


class CoinbaseConnector(MarketDataConnector):
    def parse_product_book(self, payload: Dict[str, Any], now_ms: Optional[int] = None) -> Optional[NormalizedQuote]:
        pb = payload.get("pricebook", {})
        product_id = pb.get("product_id", "")
        bids_raw, asks_raw = pb.get("bids", []), pb.get("asks", [])
        if not product_id or not bids_raw or not asks_raw:
            return None
        bids = [OrderBookLevel(float(x["price"]), float(x["size"])) for x in bids_raw[:10] if float(x["price"]) > 0]
        asks = [OrderBookLevel(float(x["price"]), float(x["size"])) for x in asks_raw[:10] if float(x["price"]) > 0]
        if not bids or not asks or bids[0].price > asks[0].price:
            return None
        canonical, base, quote_ccy = normalize_cex_symbol(product_id)
        fees = self.config.get("fees", {})
        return NormalizedQuote(
            venue_id="coinbase", venue_name=self.config.get("name", "Coinbase Advanced"), venue_type=VenueType.CEX,
            symbol=canonical, base_asset=base, quote_asset=quote_ccy, bid_price=bids[0].price, ask_price=asks[0].price,
            bid_size=bids[0].size, ask_size=asks[0].size, bids=bids, asks=asks,
            maker_fee_bps=float(fees.get("maker_bps", 40.0)), taker_fee_bps=float(fees.get("taker_bps", 60.0)),
            liquidity_usd=sum(b.price * b.size for b in bids) + sum(a.price * a.size for a in asks),
            timestamp_ms=now_ms or int(time.time() * 1000), source_provider="coinbase_product_book",
        )

    def fetch_quotes(self, symbols: Optional[List[str]] = None) -> tuple[List[NormalizedQuote], DataSourceHealth]:
        start = time.monotonic()
        now_ms = int(time.time() * 1000)
        quotes: List[NormalizedQuote] = []
        try:
            for sym in (symbols or ["BTC/USD", "ETH/USD", "SOL/USD"]):
                url = f"{self.config['rest_base_url']}{self.config['endpoints']['product_book']}?product_id={sym.replace('/', '-')}&limit=10"
                q = self.parse_product_book(self._http_get_json(url), now_ms=now_ms)
                if q:
                    quotes.append(q)
            return quotes, DataSourceHealth("coinbase", True, (time.monotonic() - start) * 1000, now_ms, len(quotes))
        except Exception as exc:
            return quotes, DataSourceHealth("coinbase", False, (time.monotonic() - start) * 1000, now_ms, len(quotes), str(exc), self._consecutive_failures)


class KrakenConnector(MarketDataConnector):
    def parse_ticker_result(self, payload: Dict[str, Any], now_ms: Optional[int] = None) -> List[NormalizedQuote]:
        ts = now_ms or int(time.time() * 1000)
        fees = self.config.get("fees", {})
        quotes: List[NormalizedQuote] = []
        for pair_key, item in payload.get("result", {}).items():
            ask_arr, bid_arr = item.get("a", []), item.get("b", [])
            if len(ask_arr) < 3 or len(bid_arr) < 3:
                continue
            ask, bid = float(ask_arr[0]), float(bid_arr[0])
            if bid <= 0 or ask <= 0 or bid > ask:
                continue
            ask_sz, bid_sz = float(ask_arr[2]), float(bid_arr[2])
            canonical, base, quote_ccy = normalize_cex_symbol(pair_key)
            quotes.append(
                NormalizedQuote(
                    venue_id="kraken", venue_name=self.config.get("name", "Kraken Spot"), venue_type=VenueType.CEX,
                    symbol=canonical, base_asset=base, quote_asset=quote_ccy, bid_price=bid, ask_price=ask,
                    bid_size=bid_sz, ask_size=ask_sz,
                    bids=[OrderBookLevel(bid, bid_sz)] if bid_sz > 0 else [],
                    asks=[OrderBookLevel(ask, ask_sz)] if ask_sz > 0 else [],
                    maker_fee_bps=float(fees.get("maker_bps", 25.0)), taker_fee_bps=float(fees.get("taker_bps", 40.0)),
                    liquidity_usd=(bid * bid_sz + ask * ask_sz), timestamp_ms=ts, source_provider="kraken_public_ticker",
                )
            )
        return quotes

    def fetch_quotes(self, symbols: Optional[List[str]] = None) -> tuple[List[NormalizedQuote], DataSourceHealth]:
        start = time.monotonic()
        now_ms = int(time.time() * 1000)
        try:
            pairs = ",".join(s.replace("/", "").replace("BTC", "XBT") for s in (symbols or ["BTC/USD", "ETH/USD", "SOL/USD"]))
            url = f"{self.config['rest_base_url']}{self.config['endpoints']['ticker']}?pair={pairs}"
            quotes = self.parse_ticker_result(self._http_get_json(url), now_ms=now_ms)
            return quotes, DataSourceHealth("kraken", True, (time.monotonic() - start) * 1000, now_ms, len(quotes))
        except Exception as exc:
            return [], DataSourceHealth("kraken", False, (time.monotonic() - start) * 1000, now_ms, 0, str(exc), self._consecutive_failures)


class GateIOConnector(MarketDataConnector):
    """Gate.io v4 public spot tickers connector."""

    def parse_tickers(self, payload: List[Dict[str, Any]], now_ms: Optional[int] = None) -> List[NormalizedQuote]:
        ts = now_ms or int(time.time() * 1000)
        fees = self.config.get("fees", {})
        quotes: List[NormalizedQuote] = []
        for item in payload:
            bid = float(item.get("highest_bid") or 0)
            ask = float(item.get("lowest_ask") or 0)
            if bid <= 0 or ask <= 0 or bid > ask:
                continue
            canonical, base, quote_ccy = normalize_cex_symbol(item.get("currency_pair", ""))
            if not quote_ccy:
                continue
            quotes.append(
                NormalizedQuote(
                    venue_id="gateio", venue_name=self.config.get("name", "Gate.io Spot"), venue_type=VenueType.CEX,
                    symbol=canonical, base_asset=base, quote_asset=quote_ccy, bid_price=bid, ask_price=ask,
                    maker_fee_bps=float(fees.get("maker_bps", 10.0)), taker_fee_bps=float(fees.get("taker_bps", 10.0)),
                    volume_24h_usd=float(item.get("quote_volume") or 0), liquidity_usd=250_000.0,
                    timestamp_ms=ts, source_provider="gateio_v4_tickers",
                )
            )
        return quotes

    def fetch_quotes(self, symbols: Optional[List[str]] = None) -> tuple[List[NormalizedQuote], DataSourceHealth]:
        start = time.monotonic()
        now_ms = int(time.time() * 1000)
        try:
            url = f"{self.config['rest_base_url']}{self.config['endpoints']['tickers']}"
            data = self._http_get_json(url)
            quotes = self.parse_tickers(data if isinstance(data, list) else [data], now_ms=now_ms)
            if symbols:
                quotes = [q for q in quotes if q.symbol in set(symbols)]
            return quotes, DataSourceHealth("gateio", True, (time.monotonic() - start) * 1000, now_ms, len(quotes))
        except Exception as exc:
            return [], DataSourceHealth("gateio", False, (time.monotonic() - start) * 1000, now_ms, 0, str(exc), self._consecutive_failures)


class KuCoinConnector(MarketDataConnector):
    """KuCoin v1 allTickers connector."""

    def parse_all_tickers(self, payload: Dict[str, Any], now_ms: Optional[int] = None) -> List[NormalizedQuote]:
        data = payload.get("data", {})
        ts = int(data.get("time") or now_ms or int(time.time() * 1000))
        fees = self.config.get("fees", {})
        quotes: List[NormalizedQuote] = []
        for item in data.get("ticker", []):
            bid = float(item.get("buy") or 0)
            ask = float(item.get("sell") or 0)
            if bid <= 0 or ask <= 0 or bid > ask:
                continue
            canonical, base, quote_ccy = normalize_cex_symbol(item.get("symbol", ""))
            if not quote_ccy:
                continue
            quotes.append(
                NormalizedQuote(
                    venue_id="kucoin", venue_name=self.config.get("name", "KuCoin Spot"), venue_type=VenueType.CEX,
                    symbol=canonical, base_asset=base, quote_asset=quote_ccy, bid_price=bid, ask_price=ask,
                    maker_fee_bps=float(fees.get("maker_bps", 10.0)), taker_fee_bps=float(fees.get("taker_bps", 10.0)),
                    volume_24h_usd=float(item.get("volValue") or 0), liquidity_usd=250_000.0,
                    timestamp_ms=ts, source_provider="kucoin_v1_allTickers",
                )
            )
        return quotes

    def fetch_quotes(self, symbols: Optional[List[str]] = None) -> tuple[List[NormalizedQuote], DataSourceHealth]:
        start = time.monotonic()
        now_ms = int(time.time() * 1000)
        try:
            url = f"{self.config['rest_base_url']}{self.config['endpoints']['all_tickers']}"
            quotes = self.parse_all_tickers(self._http_get_json(url), now_ms=now_ms)
            if symbols:
                quotes = [q for q in quotes if q.symbol in set(symbols)]
            return quotes, DataSourceHealth("kucoin", True, (time.monotonic() - start) * 1000, now_ms, len(quotes))
        except Exception as exc:
            return [], DataSourceHealth("kucoin", False, (time.monotonic() - start) * 1000, now_ms, 0, str(exc), self._consecutive_failures)


class BitgetConnector(MarketDataConnector):
    """Bitget v2 spot market tickers connector."""

    def parse_tickers(self, payload: Dict[str, Any], now_ms: Optional[int] = None) -> List[NormalizedQuote]:
        ts_fallback = now_ms or int(time.time() * 1000)
        fees = self.config.get("fees", {})
        quotes: List[NormalizedQuote] = []
        for item in payload.get("data", []):
            bid = float(item.get("bidPr") or 0)
            ask = float(item.get("askPr") or 0)
            if bid <= 0 or ask <= 0 or bid > ask:
                continue
            canonical, base, quote_ccy = normalize_cex_symbol(item.get("symbol", ""))
            if not quote_ccy:
                continue
            bid_sz = float(item.get("bidSz") or 0)
            ask_sz = float(item.get("askSz") or 0)
            quotes.append(
                NormalizedQuote(
                    venue_id="bitget", venue_name=self.config.get("name", "Bitget Spot"), venue_type=VenueType.CEX,
                    symbol=canonical, base_asset=base, quote_asset=quote_ccy, bid_price=bid, ask_price=ask,
                    bid_size=bid_sz, ask_size=ask_sz,
                    bids=[OrderBookLevel(bid, bid_sz)] if bid_sz > 0 else [],
                    asks=[OrderBookLevel(ask, ask_sz)] if ask_sz > 0 else [],
                    maker_fee_bps=float(fees.get("maker_bps", 10.0)), taker_fee_bps=float(fees.get("taker_bps", 10.0)),
                    liquidity_usd=(bid * bid_sz + ask * ask_sz) or 250_000.0,
                    volume_24h_usd=float(item.get("usdtVolume") or 0),
                    timestamp_ms=int(item.get("ts") or ts_fallback), source_provider="bitget_v2_tickers",
                )
            )
        return quotes

    def fetch_quotes(self, symbols: Optional[List[str]] = None) -> tuple[List[NormalizedQuote], DataSourceHealth]:
        start = time.monotonic()
        now_ms = int(time.time() * 1000)
        try:
            url = f"{self.config['rest_base_url']}{self.config['endpoints']['tickers']}"
            quotes = self.parse_tickers(self._http_get_json(url), now_ms=now_ms)
            if symbols:
                quotes = [q for q in quotes if q.symbol in set(symbols)]
            return quotes, DataSourceHealth("bitget", True, (time.monotonic() - start) * 1000, now_ms, len(quotes))
        except Exception as exc:
            return [], DataSourceHealth("bitget", False, (time.monotonic() - start) * 1000, now_ms, 0, str(exc), self._consecutive_failures)

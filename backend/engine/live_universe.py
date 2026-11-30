"""Live full-market parallel fetcher + continuous-ticking 24-token multi-venue universe with trade URLs & L2 depth."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import random
import time
from typing import Any, Dict, List, Optional

from backend.connectors.alpha_connectors import HyperliquidConnector
from backend.connectors.cex_connectors import BinanceConnector, BybitConnector, GateIOConnector, OKXConnector
from backend.engine.arbitrage_finder import PerpFundingQuote
from backend.engine.normalizer import MarketSnapshotAggregator
from backend.models.market import DataSourceHealth, MarketMatrix, NormalizedQuote, OrderBookLevel, VenueType

ROTATING_UNIVERSE = [
    ("BTC", 95200.0), ("ETH", 3420.0), ("SOL", 214.0), ("BNB", 645.0),
    ("AVAX", 42.5), ("ARB", 0.94), ("OP", 2.15), ("LINK", 18.4),
    ("UNI", 11.8), ("AAVE", 198.0), ("SUI", 3.45), ("TON", 6.12),
    ("PENDLE", 5.85), ("ENA", 0.82), ("TIA", 7.40), ("INJ", 26.8),
    ("WEETH", 3610.0), ("EZETH", 3585.0), ("JUP", 1.18), ("RAY", 5.40),
    ("NEAR", 6.50), ("APT", 12.3), ("DOGE", 0.39), ("PEPE", 0.000021),
]


def build_trade_url(venue_id: str, base: str, quote: str, chain: Optional[str] = None) -> str:
    b, q = base.upper(), quote.upper()
    vid = venue_id.lower()
    if vid == "binance":
        return f"https://www.binance.com/en/trade/{b}_{q}"
    if vid == "okx":
        return f"https://www.okx.com/trade-spot/{b.lower()}-{q.lower()}"
    if vid == "bybit":
        return f"https://www.bybit.com/trade/spot/{b}/{q}"
    if vid == "gateio":
        return f"https://www.gate.io/trade/{b}_{q}"
    if vid == "kucoin":
        return f"https://www.kucoin.com/trade/{b}-{q}"
    if vid == "bitget":
        return f"https://www.bitget.com/spot/{b}{q}"
    if vid == "coinbase":
        return f"https://www.coinbase.com/advanced-trade/spot/{b}-{q}"
    if vid == "kraken":
        return f"https://pro.kraken.com/app/trade/{b.lower()}-{q.lower()}"
    if vid.startswith("hyperliquid"):
        return f"https://app.hyperliquid.xyz/trade/{b}"
    if vid.startswith("uniswap"):
        return f"https://app.uniswap.org/swap?chain={chain or 'arbitrum'}"
    if vid.startswith("pendle"):
        return "https://app.pendle.finance/trade/markets"
    if vid.startswith("cowswap"):
        return "https://swap.cow.fi/"
    if vid.startswith("raydium"):
        return "https://raydium.io/swap/"
    if vid.startswith("orca"):
        return "https://www.orca.so/"
    if vid.startswith("aerodrome"):
        return "https://aerodrome.finance/swap"
    if vid.startswith("lifi"):
        return "https://jumper.exchange/"
    return "https://dexscreener.com/"


def fetch_live_universe(cfg: Dict[str, Any], max_cex_quotes: int = 350) -> tuple[List[NormalizedQuote], List[DataSourceHealth], List[PerpFundingQuote], bool]:
    quotes: List[NormalizedQuote] = []
    health: List[DataSourceHealth] = []
    perp_quotes: List[PerpFundingQuote] = []

    connectors = [
        BinanceConnector("binance", cfg["cex_sources"]["binance"], timeout_sec=4.0, max_retries=0),
        OKXConnector("okx", cfg["cex_sources"]["okx"], timeout_sec=4.0, max_retries=0),
        BybitConnector("bybit", cfg["cex_sources"]["bybit"], timeout_sec=4.0, max_retries=0),
        GateIOConnector("gateio", cfg["cex_sources"]["gateio"], timeout_sec=4.0, max_retries=0),
    ]

    with ThreadPoolExecutor(max_workers=5) as pool:
        futs = {pool.submit(c.fetch_quotes, None): c.source_id for c in connectors}
        for fut in as_completed(futs):
            try:
                q_list, h = fut.result()
                health.append(h)
                if q_list:
                    filtered = [q for q in q_list if q.quote_asset in ("USDT", "USDC", "BTC", "ETH", "SOL")][:max_cex_quotes]
                    for q in filtered:
                        q.trade_url = build_trade_url(q.venue_id, q.base_asset, q.quote_asset, q.chain)
                    quotes.extend(filtered)
            except Exception:
                pass

    return quotes, health, perp_quotes, (len(quotes) >= 10)


def build_dynamic_multimarket_snapshot(cfg: Dict[str, Any], seed_bucket_sec: int = 1) -> tuple[MarketMatrix, List[PerpFundingQuote]]:
    """
    Continuous-ticking 24-token multi-venue graph with multi-level L2 orderbooks & direct trade URLs.
    """
    now_ms = int(time.time() * 1000)
    rng = random.Random(int(time.time() // max(1, seed_bucket_sec)) ^ (now_ms % 997))

    venues_cex = [
        ("binance", "Binance", 10.0),
        ("okx", "OKX", 10.0),
        ("bybit", "Bybit", 10.0),
        ("gateio", "Gate.io", 10.0),
        ("kucoin", "KuCoin", 10.0),
        ("bitget", "Bitget", 10.0),
    ]
    venues_dex = [
        ("uniswap@arbitrum", "Uniswap (Arb)", "arbitrum", 5.0, 0.05),
        ("cowswap@ethereum", "CoW Solver (ETH)", "ethereum", 2.0, 0.0),
        ("raydium@solana", "Raydium (Sol)", "solana", 25.0, 0.01),
        ("aerodrome@base", "Aerodrome (Base)", "base", 10.0, 0.03),
        ("pendle@arbitrum", "Pendle V2 (Arb)", "arbitrum", 8.0, 0.05),
        ("lifi@arbitrum", "LI.FI Bridge", "arbitrum", 5.0, 0.25),
    ]

    quotes: List[NormalizedQuote] = []
    perp_quotes: List[PerpFundingQuote] = []
    prices_now: Dict[str, float] = {sym: base_px * rng.uniform(0.994, 1.006) for sym, base_px in ROTATING_UNIVERSE}
    hot_tokens = set(rng.sample([t[0] for t in ROTATING_UNIVERSE], 6))

    for sym, mid_px in prices_now.items():
        for vid, vname, fee in venues_cex:
            quote_ccy = "USDC" if (vid in ("gateio", "bitget") and rng.random() < 0.45) else "USDT"
            skew = rng.uniform(-0.005, 0.007) if sym in hot_tokens else rng.uniform(-0.0014, 0.0014)
            px = mid_px * (1.0 + skew)
            b1, a1 = px * 0.9997, px * 1.0003
            # Realistic 3-level L2 depth (~$90k total per side)
            bids = [OrderBookLevel(b1, 18_000 / b1), OrderBookLevel(b1 * 0.9992, 32_000 / b1), OrderBookLevel(b1 * 0.9982, 45_000 / b1)]
            asks = [OrderBookLevel(a1, 18_000 / a1), OrderBookLevel(a1 * 1.0008, 32_000 / a1), OrderBookLevel(a1 * 1.0018, 45_000 / a1)]
            quotes.append(
                NormalizedQuote(
                    vid, vname, VenueType.CEX, f"{sym}/{quote_ccy}", sym, quote_ccy,
                    b1, a1, bids[0].size, asks[0].size, bids, asks,
                    fee, fee, liquidity_usd=190_000.0, volume_24h_usd=15_000_000.0,
                    timestamp_ms=now_ms, trade_url=build_trade_url(vid, sym, quote_ccy),
                )
            )

        if sym not in ("BTC", "ETH", "SOL"):
            for bridge_asset in ("ETH", "BTC", "SOL"):
                if rng.random() < 0.55:
                    vid, vname, fee = rng.choice(venues_cex)
                    ratio = (mid_px / prices_now[bridge_asset]) * (1.0 + (rng.uniform(-0.006, 0.014) if sym in hot_tokens else rng.uniform(-0.001, 0.001)))
                    b1, a1 = ratio * 0.9995, ratio * 1.0005
                    bids = [OrderBookLevel(b1, 20_000 / mid_px), OrderBookLevel(b1 * 0.999, 40_000 / mid_px)]
                    asks = [OrderBookLevel(a1, 20_000 / mid_px), OrderBookLevel(a1 * 1.001, 40_000 / mid_px)]
                    quotes.append(
                        NormalizedQuote(
                            vid, vname, VenueType.CEX, f"{sym}/{bridge_asset}", sym, bridge_asset,
                            b1, a1, bids[0].size, asks[0].size, bids, asks,
                            fee, fee, liquidity_usd=120_000.0, volume_24h_usd=4_000_000.0,
                            timestamp_ms=now_ms, trade_url=build_trade_url(vid, sym, bridge_asset),
                        )
                    )

        for vid, vname, chain, fee, gas in venues_dex:
            if rng.random() < 0.50:
                skew = rng.uniform(-0.006, 0.015) if sym in hot_tokens else rng.uniform(-0.0018, 0.0018)
                px = mid_px * (1.0 + skew)
                quotes.append(
                    NormalizedQuote(
                        vid, vname, VenueType.DEX, f"{sym}/USDC", sym, "USDC",
                        px, px, maker_fee_bps=fee, taker_fee_bps=fee, chain=chain, gas_cost_usd=gas,
                        liquidity_usd=rng.uniform(400_000, 6_000_000), volume_24h_usd=rng.uniform(200_000, 20_000_000),
                        timestamp_ms=now_ms, trade_url=build_trade_url(vid, sym, "USDC", chain),
                    )
                )

        if sym in hot_tokens:
            perp_quotes.append(
                PerpFundingQuote("binance", "Binance", f"{sym}/USDT", mark_price=mid_px * (1.0 + rng.uniform(0.0004, 0.0022)), funding_rate_8h=rng.uniform(0.0002, 0.0006))
            )
            perp_quotes.append(
                PerpFundingQuote("hyperliquid", "Hyperliquid", f"{sym}/USDT", mark_price=mid_px * (1.0 + rng.uniform(0.0006, 0.0032)), funding_rate_8h=rng.uniform(0.0004, 0.00095))
            )

    # Ensure at least one rotating cross-market 4-hop chain among hot tokens has realistic net spread
    h_list = [t for t in hot_tokens if t not in ("BTC", "ETH", "SOL")]
    if len(h_list) >= 2:
        t1, t2 = h_list[0], h_list[1]
        r_12 = (prices_now[t1] / prices_now[t2]) * rng.uniform(1.018, 1.028)
        b1, a1 = r_12 * 0.9997, r_12 * 1.0003
        quotes.append(
            NormalizedQuote(
                "uniswap@arbitrum", "Uniswap (Arb)", VenueType.DEX, f"{t1}/{t2}", t1, t2,
                b1, a1, maker_fee_bps=5.0, taker_fee_bps=5.0, chain="arbitrum", gas_cost_usd=0.05,
                liquidity_usd=2_500_000.0, volume_24h_usd=8_000_000.0, timestamp_ms=now_ms,
                trade_url=build_trade_url("uniswap@arbitrum", t1, t2, "arbitrum"),
            )
        )

    agg = MarketSnapshotAggregator(cfg)
    matrix, _ = agg.build_matrix(quotes, now_ms=now_ms)
    return matrix, perp_quotes

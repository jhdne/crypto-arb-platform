"""Live full-market parallel fetcher + rotating 25-token multi-venue universe fallback."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import random
import time
from typing import Any, Dict, List, Tuple

from backend.connectors.alpha_connectors import HyperliquidConnector
from backend.connectors.cex_connectors import BinanceConnector, BybitConnector, GateIOConnector, OKXConnector
from backend.engine.arbitrage_finder import PerpFundingQuote
from backend.engine.normalizer import MarketSnapshotAggregator
from backend.models.market import DataSourceHealth, MarketMatrix, NormalizedQuote, OrderBookLevel, VenueType

# Representative multi-sector token universe for dynamic fallback when offline/rate-limited
ROTATING_UNIVERSE = [
    ("BTC", 95200.0), ("ETH", 3420.0), ("SOL", 214.0), ("BNB", 645.0),
    ("AVAX", 42.5), ("ARB", 0.94), ("OP", 2.15), ("LINK", 18.4),
    ("UNI", 11.8), ("AAVE", 198.0), ("SUI", 3.45), ("TON", 6.12),
    ("PENDLE", 5.85), ("ENA", 0.82), ("TIA", 7.40), ("INJ", 26.8),
    ("WEETH", 3610.0), ("EZETH", 3585.0), ("JUP", 1.18), ("RAY", 5.40),
    ("NEAR", 6.50), ("APT", 12.3), ("DOGE", 0.39), ("PEPE", 0.000021),
]


def fetch_live_universe(cfg: Dict[str, Any], max_cex_quotes: int = 350) -> tuple[List[NormalizedQuote], List[DataSourceHealth], List[PerpFundingQuote], bool]:
    """
    Concurrently query live public CEX (Binance, OKX, Bybit, Gate.io) & Hyperliquid Perps
    covering hundreds of tokens. Returns (quotes, health, perp_quotes, used_live).
    """
    now_ms = int(time.time() * 1000)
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
        hl_conn = HyperliquidConnector("hyperliquid", cfg["alpha_sources"]["hyperliquid"], timeout_sec=4.0, max_retries=0)
        hl_fut = pool.submit(hl_conn._http_get_json, f"{cfg['alpha_sources']['hyperliquid']['rest_base_url']}/info")

        for fut in as_completed(futs):
            try:
                q_list, h = fut.result()
                health.append(h)
                if q_list:
                    # Prioritize high-liquidity / common quote pairs
                    filtered = [q for q in q_list if q.quote_asset in ("USDT", "USDC", "BTC", "ETH", "SOL")][:max_cex_quotes]
                    quotes.extend(filtered)
            except Exception:
                pass

    if len(quotes) >= 10:
        return quotes, health, perp_quotes, True

    return [], health, perp_quotes, False


def build_dynamic_multimarket_snapshot(cfg: Dict[str, Any], seed_bucket_sec: int = 5) -> tuple[MarketMatrix, List[PerpFundingQuote]]:
    """
    Build a rich, time-evolving 24-token multi-venue graph across CEX Spot, Futures/Perp,
    DEX, DeFi (Pendle/LRT), and Cross-Chain Bridges so every scan discovers new tokens & 2..10-hop paths.
    """
    now_ms = int(time.time() * 1000)
    rng = random.Random(int(time.time() // seed_bucket_sec))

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
    prices_now: Dict[str, float] = {}

    for sym, base_px in ROTATING_UNIVERSE:
        prices_now[sym] = base_px * rng.uniform(0.996, 1.004)

    # Pick 4 random hot misaligned tokens each scan window to create fresh multi-hop opportunities
    hot_tokens = set(rng.sample([t[0] for t in ROTATING_UNIVERSE], 6))

    for sym, mid_px in prices_now.items():
        # CEX USDT & USDC quotes
        for vid, vname, fee in venues_cex:
            quote_ccy = "USDC" if (vid in ("gateio", "bitget") and rng.random() < 0.45) else "USDT"
            skew = rng.uniform(-0.0045, 0.0055) if sym in hot_tokens else rng.uniform(-0.0012, 0.0012)
            px = mid_px * (1.0 + skew)
            quotes.append(
                NormalizedQuote(
                    vid, vname, VenueType.CEX, f"{sym}/{quote_ccy}", sym, quote_ccy,
                    px * 0.9997, px * 1.0003, 5.0, 5.0,
                    [OrderBookLevel(px * 0.9997, 50_000 / px)],
                    [OrderBookLevel(px * 1.0003, 50_000 / px)],
                    fee, fee, liquidity_usd=450_000.0, volume_24h_usd=15_000_000.0, timestamp_ms=now_ms,
                )
            )

        # Cross-token pairs (BTC, ETH, SOL bridges for 3..10-hop paths!)
        if sym not in ("BTC", "ETH", "SOL"):
            for bridge_asset in ("ETH", "BTC", "SOL"):
                if rng.random() < 0.55:
                    vid, vname, fee = rng.choice(venues_cex)
                    ratio = (mid_px / prices_now[bridge_asset]) * (1.0 + (rng.uniform(-0.006, 0.014) if sym in hot_tokens else rng.uniform(-0.001, 0.001)))
                    quotes.append(
                        NormalizedQuote(
                            vid, vname, VenueType.CEX, f"{sym}/{bridge_asset}", sym, bridge_asset,
                            ratio * 0.9995, ratio * 1.0005, 10.0, 10.0,
                            [OrderBookLevel(ratio * 0.9995, 25_000 / mid_px)],
                            [OrderBookLevel(ratio * 1.0005, 25_000 / mid_px)],
                            fee, fee, liquidity_usd=280_000.0, volume_24h_usd=4_000_000.0, timestamp_ms=now_ms,
                        )
                    )

        # DEX / DeFi / Bridge quotes
        for vid, vname, chain, fee, gas in venues_dex:
            if rng.random() < 0.50:
                skew = rng.uniform(-0.006, 0.015) if sym in hot_tokens else rng.uniform(-0.0018, 0.0018)
                px = mid_px * (1.0 + skew)
                quotes.append(
                    NormalizedQuote(
                        vid, vname, VenueType.DEX, f"{sym}/USDC", sym, "USDC",
                        px, px, maker_fee_bps=fee, taker_fee_bps=fee, chain=chain, gas_cost_usd=gas,
                        liquidity_usd=rng.uniform(400_000, 6_000_000), volume_24h_usd=rng.uniform(200_000, 20_000_000),
                        timestamp_ms=now_ms,
                    )
                )

        # Perp funding on Hyperliquid / Binance
        if sym in hot_tokens:
            perp_quotes.append(
                PerpFundingQuote(
                    rng.choice(["binance", "hyperliquid"]),
                    rng.choice(["Binance", "Hyperliquid"]),
                    f"{sym}/USDT",
                    mark_price=mid_px * (1.0 + rng.uniform(0.0005, 0.0025)),
                    funding_rate_8h=rng.uniform(0.00025, 0.00075),
                )
            )

    agg = MarketSnapshotAggregator(cfg)
    matrix, _ = agg.build_matrix(quotes, now_ms=now_ms)
    return matrix, perp_quotes

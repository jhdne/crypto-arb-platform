"""Phase 2 verification suite: CEX-CEX, DEX-DEX, CEX-DEX, Triangular, window estimation, ranking, alerts."""
from __future__ import annotations

import time
import unittest

from backend.engine.alerts import AlertDispatcher
from backend.engine.arbitrage_finder import ArbitrageDiscoveryEngine
from backend.engine.normalizer import load_sources_config
from backend.models.arbitrage import AlertSeverity, ArbStrategyType
from backend.models.market import MarketMatrix, NormalizedQuote, OrderBookLevel, VenueType


class TestPhase2ArbitrageEngine(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = load_sources_config()
        self.now_ms = int(time.time() * 1000)
        self.finder = ArbitrageDiscoveryEngine(self.cfg)

    def _build_multi_venue_matrix(self) -> MarketMatrix:
        m = MarketMatrix(captured_at_ms=self.now_ms)
        # 1. CEX-CEX: BTC/USDT cheaper on Binance (95000 ask), higher on OKX (95600 bid)
        m.add_quote(
            NormalizedQuote(
                venue_id="binance",
                venue_name="Binance Spot",
                venue_type=VenueType.CEX,
                symbol="BTC/USDT",
                base_asset="BTC",
                quote_asset="USDT",
                bid_price=94990.0,
                ask_price=95000.0,
                bids=[OrderBookLevel(94990.0, 2.0)],
                asks=[OrderBookLevel(95000.0, 2.0)],
                maker_fee_bps=10.0,
                taker_fee_bps=10.0,
                liquidity_usd=380_000.0,
                timestamp_ms=self.now_ms,
            )
        )
        m.add_quote(
            NormalizedQuote(
                venue_id="okx",
                venue_name="OKX Spot",
                venue_type=VenueType.CEX,
                symbol="BTC/USDT",
                base_asset="BTC",
                quote_asset="USDT",
                bid_price=95600.0,
                ask_price=95620.0,
                bids=[OrderBookLevel(95600.0, 2.0)],
                asks=[OrderBookLevel(95620.0, 2.0)],
                maker_fee_bps=8.0,
                taker_fee_bps=10.0,
                liquidity_usd=380_000.0,
                timestamp_ms=self.now_ms,
            )
        )

        # 2. CEX-DEX: ETH/USDC cheaper on Bybit (3400 ask), higher on Uniswap@Arbitrum (3445 bid)
        m.add_quote(
            NormalizedQuote(
                venue_id="bybit",
                venue_name="Bybit Spot",
                venue_type=VenueType.CEX,
                symbol="ETH/USDC",
                base_asset="ETH",
                quote_asset="USDC",
                bid_price=3399.0,
                ask_price=3400.0,
                bids=[OrderBookLevel(3399.0, 50.0)],
                asks=[OrderBookLevel(3400.0, 50.0)],
                maker_fee_bps=10.0,
                taker_fee_bps=10.0,
                liquidity_usd=340_000.0,
                timestamp_ms=self.now_ms,
            )
        )
        m.add_quote(
            NormalizedQuote(
                venue_id="uniswap@arbitrum",
                venue_name="Uniswap (Arbitrum)",
                venue_type=VenueType.DEX,
                symbol="ETH/USDC",
                base_asset="ETH",
                quote_asset="USDC",
                bid_price=3445.0,
                ask_price=3445.0,
                maker_fee_bps=5.0,
                taker_fee_bps=5.0,
                chain="arbitrum",
                gas_cost_usd=0.05,
                liquidity_usd=4_000_000.0,
                volume_24h_usd=10_000_000.0,
                timestamp_ms=self.now_ms,
            )
        )

        # 3. DEX-DEX (same chain Solana): SOL/USDC Raydium (210.0) vs Orca (215.5) (~260 bps > 145 bps friction)
        m.add_quote(
            NormalizedQuote(
                venue_id="raydium@solana",
                venue_name="Raydium (Solana)",
                venue_type=VenueType.DEX,
                symbol="SOL/USDC",
                base_asset="SOL",
                quote_asset="USDC",
                bid_price=210.0,
                ask_price=210.0,
                maker_fee_bps=25.0,
                taker_fee_bps=25.0,
                chain="solana",
                gas_cost_usd=0.01,
                liquidity_usd=2_000_000.0,
                volume_24h_usd=5_000_000.0,
                timestamp_ms=self.now_ms,
            )
        )
        m.add_quote(
            NormalizedQuote(
                venue_id="orca@solana",
                venue_name="Orca (Solana)",
                venue_type=VenueType.DEX,
                symbol="SOL/USDC",
                base_asset="SOL",
                quote_asset="USDC",
                bid_price=215.5,
                ask_price=215.5,
                maker_fee_bps=20.0,
                taker_fee_bps=20.0,
                chain="solana",
                gas_cost_usd=0.01,
                liquidity_usd=2_000_000.0,
                volume_24h_usd=4_000_000.0,
                timestamp_ms=self.now_ms,
            )
        )

        # 4. False positive guard: tiny spread wiped out by fees (20.00 vs 20.01)
        m.add_quote(
            NormalizedQuote(
                venue_id="binance",
                venue_name="Binance Spot",
                venue_type=VenueType.CEX,
                symbol="LINK/USDT",
                base_asset="LINK",
                quote_asset="USDT",
                bid_price=19.99,
                ask_price=20.00,
                taker_fee_bps=10.0,
                timestamp_ms=self.now_ms,
            )
        )
        m.add_quote(
            NormalizedQuote(
                venue_id="okx",
                venue_name="OKX Spot",
                venue_type=VenueType.CEX,
                symbol="LINK/USDT",
                base_asset="LINK",
                quote_asset="USDT",
                bid_price=20.01,
                ask_price=20.02,
                taker_fee_bps=10.0,
                timestamp_ms=self.now_ms,
            )
        )
        return m

    def test_discover_all_pairwise_strategies_and_ranking(self) -> None:
        matrix = self._build_multi_venue_matrix()
        opps = self.finder.discover_all(matrix, notional_usd=10_000.0, include_triangular=False)
        strategies = {o.strategy_type for o in opps}
        self.assertIn(ArbStrategyType.CEX_CEX, strategies)
        self.assertIn(ArbStrategyType.CEX_DEX, strategies)
        self.assertIn(ArbStrategyType.DEX_DEX, strategies)
        self.assertFalse(any("LINK/USDT" in o.title for o in opps))
        scores = [o.opportunity_score for o in opps]
        self.assertEqual(scores, sorted(scores, reverse=True))
        self.assertEqual([o.rank for o in opps], list(range(1, len(opps) + 1)))

    def test_triangular_any_token_arbitrage(self) -> None:
        m = MarketMatrix(captured_at_ms=self.now_ms)
        m.add_quote(
            NormalizedQuote(
                venue_id="binance",
                venue_name="Binance Spot",
                venue_type=VenueType.CEX,
                symbol="BTC/USDT",
                base_asset="BTC",
                quote_asset="USDT",
                bid_price=94990.0,
                ask_price=95000.0,
                bids=[OrderBookLevel(94990.0, 5.0)],
                asks=[OrderBookLevel(95000.0, 5.0)],
                taker_fee_bps=10.0,
                liquidity_usd=500_000.0,
                timestamp_ms=self.now_ms,
            )
        )
        m.add_quote(
            NormalizedQuote(
                venue_id="binance",
                venue_name="Binance Spot",
                venue_type=VenueType.CEX,
                symbol="ETH/BTC",
                base_asset="ETH",
                quote_asset="BTC",
                bid_price=1.0 / 28.5,
                ask_price=1.0 / 28.5,
                bids=[OrderBookLevel(1.0 / 28.5, 100.0)],
                asks=[OrderBookLevel(1.0 / 28.5, 100.0)],
                taker_fee_bps=10.0,
                liquidity_usd=500_000.0,
                timestamp_ms=self.now_ms,
            )
        )
        m.add_quote(
            NormalizedQuote(
                venue_id="binance",
                venue_name="Binance Spot",
                venue_type=VenueType.CEX,
                symbol="ETH/USDT",
                base_asset="ETH",
                quote_asset="USDT",
                bid_price=3400.0,
                ask_price=3402.0,
                bids=[OrderBookLevel(3400.0, 100.0)],
                asks=[OrderBookLevel(3402.0, 100.0)],
                taker_fee_bps=10.0,
                liquidity_usd=500_000.0,
                timestamp_ms=self.now_ms,
            )
        )
        opps = self.finder.discover_all(m, notional_usd=10_000.0, include_triangular=True)
        tri = [o for o in opps if o.strategy_type == ArbStrategyType.TRIANGULAR]
        self.assertGreaterEqual(len(tri), 1)
        self.assertGreater(tri[0].profit.net_profit_usd, 100.0)
        self.assertLess(tri[0].window.estimated_window_sec, 5.0)

    def test_alert_dispatcher_and_cooldown(self) -> None:
        matrix = self._build_multi_venue_matrix()
        opps = self.finder.discover_all(matrix, notional_usd=10_000.0, include_triangular=False)
        dispatcher = AlertDispatcher(min_score=20.0, min_net_profit_usd=5.0, cooldown_sec=60.0)
        alerts_t0 = dispatcher.dispatch(opps, now_sec=1000.0)
        self.assertEqual(len(alerts_t0), len(opps))
        self.assertIn(alerts_t0[0].severity, (AlertSeverity.CRITICAL, AlertSeverity.HIGH))
        alerts_t1 = dispatcher.dispatch(opps, now_sec=1020.0)
        self.assertEqual(len(alerts_t1), 0)
        alerts_t2 = dispatcher.dispatch(opps, now_sec=1070.0)
        self.assertEqual(len(alerts_t2), len(opps))


if __name__ == "__main__":
    unittest.main()

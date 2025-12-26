"""
Aggressive Scalping Strategy - Main Orchestrator

Delegates to specialized strategies based on trading session:
- New York Session: New York Fabian Strategy (trend following)
- London Session: London Mean Reversion Strategy (fade breakouts)

This file serves as the main entry point and session-based routing.
"""

import pandas as pd
from typing import Dict, Optional
from datetime import datetime, time
import logging

from bot.core.price_cache import get_price_cache

from .london_mean_reversion import FabianMeanReversionStrategy
from .new_york_fabian import NewYorkFabianStrategy


class AggressiveScalpingStrategy:
    """
    Main orchestrator for aggressive scalping strategies.

    Delegates to specialized strategies based on trading session:
    - New York Session: New York Fabian Strategy (trend following)
    - London Session: London Mean Reversion Strategy (fade breakouts)
    """

    def __init__(self, config: dict, logger: Optional[logging.Logger] = None, api=None):
        """
        Initialize the aggressive scalping strategy orchestrator.

        Args:
            config: Bot configuration dict
            logger: Optional logger instance
            api: CoinDCX API instance for fallback REST calls
        """
        self.config = config
        self.logger = logger or logging.getLogger(__name__)
        self.api = api

        # Initialize specialized strategies
        self.new_york_strategy = NewYorkFabianStrategy(config, logger)
        self.london_strategy = FabianMeanReversionStrategy(config, logger)

        # Expose configuration attributes that main.py expects
        self.analysis_timeframe = (
            self.config.get("strategy", {})
            .get("aggressive_scalping", {})
            .get("analysis_timeframe", "5m")
        )
        self.execution_timeframe = (
            self.config.get("strategy", {})
            .get("aggressive_scalping", {})
            .get("execution_timeframe", "1m")
        )
        self.profile_timeframe = (
            self.config.get("strategy", {})
            .get("aggressive_scalping", {})
            .get("profile_timeframe", "5m")
        )

        # Session times (UTC)
        self.new_york_open = time(00, 00)  # 9:30 AM EST = 1:30 PM UTC
        self.new_york_close = time(00, 59)  # 4:00 PM EST = 8:00 PM UTC
        self.london_open = time(00, 00)  # 8:00 AM GMT = 8:00 AM UTC
        self.london_close = time(23, 59)  # 4:30 PM GMT = 4:30 PM UTC

    async def initialize_pivot_points(self, symbols: list) -> None:
        """
        Initialize pivot points for all symbols.

        This is required for the New York Fabian strategy's SL/TP calculations.
        Pivot points are cached and reused across strategy calls.
        """
        # Delegate to New York Fabian strategy since it uses pivot points
        pass

    def _get_current_session(self, timestamp: Optional[datetime] = None) -> str:
        """Determine current trading session."""
        if timestamp is not None:
            now = timestamp.time()
        else:
            now = datetime.now().time()

        if self.new_york_open <= now <= self.new_york_close:
            return "new_york"
        elif self.london_open <= now <= self.london_close:
            return "london"
        else:
            return "off_hours"

    def _is_valid_session(self, timestamp: Optional[datetime] = None) -> bool:
        """Check if current time is within valid trading session."""
        session = self._get_current_session(timestamp)
        return session in ["new_york", "london"]

    async def generate_signal(
        self,
        symbol: str,
        df_analysis: pd.DataFrame,
        df_1m: pd.DataFrame,
        df_profile: Optional[pd.DataFrame] = None,
        timestamp: Optional[datetime] = None,
    ) -> Optional[Dict[str, any]]:  # pyright: ignore[reportGeneralTypeIssues]
        """
        Generate trading signal by delegating to appropriate session strategy.

        Args:
            symbol: Trading symbol
            df_analysis: Analysis timeframe candles (5m)
            df_1m: 1-minute candles for execution
            df_profile: Optional profile timeframe candles
            timestamp: Optional datetime for backtesting

        Returns:
            Signal dict or None
        """
        # Determine current session
        current_session = self._get_current_session(timestamp)

        current_price = await get_price_cache().get_price(symbol)
        if not current_price:
            self.logger.debug(f"[{symbol}] No price data available")
            return None

        if current_session == "new_york":
            self.logger.debug(
                f"[{symbol}] 🗽 New York session detected - using New York Fabian strategy"
            )
            return await self.new_york_strategy.generate_signal(
                symbol, df_analysis, df_1m, df_profile, current_price
            )

        elif current_session == "london":
            self.logger.debug(
                f"[{symbol}] 🇬🇧 London session detected - using London Mean Reversion strategy"
            )
            return await self.london_strategy.generate_signal(
                symbol, df_analysis, df_1m, current_price
            )

        else:
            self.logger.debug(f"[{symbol}] Outside trading session ({current_session})")
            return None

    async def _check_minimum_liquidity(self, symbol: str) -> bool:
        """
        Check if symbol has sufficient liquidity for reliable scalping.

        This is a common method used by both strategies.
        """
        try:
            from ..core.price_cache import get_price_cache

            # Liquidity thresholds for scalping
            liquidity_mode = self.config.get("trading", {}).get(
                "liquidity_mode", "strict"
            )

            # If liquidity mode is permissive, return True
            if liquidity_mode == "permissive":
                return True
            else:
                # Strict thresholds (default) - high quality but fewer signals
                max_spread_pct = 1.0  # Maximum 1.0% spread
                min_depth_usdt = 5000  # Minimum $5k depth
                min_trade_volume = 25  # Minimum 25 units traded

            price_cache = get_price_cache()

            # Get real-time order book data
            order_book = await price_cache.get_order_book(symbol)
            if not order_book:
                self.logger.debug(f"[{symbol}] 📊 No order book data available")
                return False

            # Get recent trades for volume assessment
            recent_trades = await price_cache.get_recent_trades(symbol, limit=50)

            # Analyze order book depth and spread
            bids = order_book.get("bids", [])
            asks = order_book.get("asks", [])

            if not bids or not asks:
                self.logger.debug(f"[{symbol}] 📊 Incomplete order book data")
                return False

            # Calculate spread (as percentage)
            best_bid = bids[0][0] if bids else 0
            best_ask = asks[0][0] if asks else float("inf")
            spread_pct = (
                ((best_ask - best_bid) / best_bid) * 100
                if best_bid > 0
                else float("inf")
            )

            # Calculate order book depth (top 5 levels)
            bid_volume_top5 = sum(size for _, size in bids[:5])
            ask_volume_top5 = sum(size for _, size in asks[:5])
            total_depth_top5 = bid_volume_top5 + ask_volume_top5

            # Calculate recent trade volume (last 50 trades)
            recent_trade_volume = sum(
                trade.get("quantity", 0) for trade in recent_trades
            )

            # Get current price for USDT conversion
            current_price = await price_cache.get_price(symbol) or best_bid
            depth_usdt = total_depth_top5 * current_price if current_price else 0

            # Assess liquidity
            spread_ok = spread_pct <= max_spread_pct
            depth_ok = depth_usdt >= min_depth_usdt
            volume_ok = recent_trade_volume >= min_trade_volume

            liquidity_ok = spread_ok and depth_ok and volume_ok

            if not liquidity_ok:
                self.logger.debug(
                    f"[{symbol}] 📊 Insufficient liquidity: "
                    f"spread={spread_pct:.2f}%, depth=${depth_usdt:.0f}, "
                    f"recent_trades={recent_trade_volume:.1f} "
                    f"(required: spread≤{max_spread_pct}%, depth≥${min_depth_usdt:.0f}, volume≥{min_trade_volume})"
                )
                return False

            self.logger.debug(
                f"[{symbol}] ✅ Liquidity sufficient: "
                f"spread={spread_pct:.2f}%, depth=${depth_usdt:.0f}, "
                f"recent_trades={recent_trade_volume:.1f} "
                f"(meets scalping requirements)"
            )
            return True

        except Exception as e:
            self.logger.debug(f"[{symbol}] Error checking liquidity: {e}")
            return False  # Conservative approach - skip on error

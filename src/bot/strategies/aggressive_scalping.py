"""
Trend-Based Volume Profile Strategy - Directional Touch Entries

Simple algorithm:
1. Create POC/VAH/VAL levels from periods with clear institutional trends
2. Check if price is moving towards any value area
3. If price came from above and touches VAL/VAH/POC → LONG
4. If price came from below and touches VAL/VAH/POC → SHORT
5. Enter immediately at current price on touch
"""

import pandas as pd
from typing import Dict, Optional, List, Tuple
from datetime import datetime, time
import logging
import numpy as np

from bot.core.price_cache import get_price_cache


class TrendVolumeProfileStrategy:
    """
    Trend-Based Volume Profile Strategy - Directional Touch Entries

    Simple algorithm:
    1. Create POC/VAH/VAL levels from periods with clear institutional trends
    2. Check if price is moving towards any value area
    3. If price came from above and touches VAL/VAH/POC → LONG
    4. If price came from below and touches VAL/VAH/POC → SHORT
    5. Enter immediately at current price on touch
    """

    def __init__(self, config: dict, logger: Optional[logging.Logger] = None, api=None):
        """
        Initialize the Trend Volume Profile strategy.

        Args:
            config: Bot configuration dict
            logger: Optional logger instance
            api: CoinDCX API instance for fallback REST calls
        """
        self.config = config
        self.logger = logger or logging.getLogger(__name__)
        self.api = api

        # Strategy configuration
        strategy_config = config.get("strategy", {}).get("aggressive_scalping", {})

        # Trend detection settings
        self.trend_lookback_candles = strategy_config.get("trend_lookback_candles", 20)
        self.trend_threshold_percent = strategy_config.get(
            "trend_threshold_percent", 0.005
        )  # 0.5%
        self.volume_profile_window = strategy_config.get("volume_profile_window", 50)

        # Touch detection
        self.touch_tolerance_percent = strategy_config.get(
            "touch_tolerance_percent", 0.001
        )  # 0.1%
        self.min_approach_distance = strategy_config.get(
            "min_approach_distance", 0.003
        )  # 0.3%

        # Risk management
        self.stop_loss_buffer_percent = strategy_config.get(
            "stop_loss_buffer_percent", 0.002
        )  # 0.2%
        self.take_profit_buffer_percent = strategy_config.get(
            "take_profit_buffer_percent", 0.004
        )  # 0.4%
        self.max_risk_reward_ratio = strategy_config.get("max_risk_reward_ratio", 2.0)

        # Expose configuration attributes that main.py expects
        self.analysis_timeframe = "1m"
        self.execution_timeframe = "1m"
        self.profile_timeframe = "1m"

        # Storage for trend-based levels
        self.trend_levels = {}  # {symbol: {'uptrend_levels': [], 'downtrend_levels': []}}

        # Session times (UTC) - allow anytime
        self.new_york_open = time(0, 0)
        self.new_york_close = time(23, 59)
        self.london_open = time(0, 0)
        self.london_close = time(23, 59)

    def _identify_trend_periods(self, df: pd.DataFrame) -> List[Tuple[int, int, str]]:
        """
        Identify periods with clear institutional uptrends or downtrends.
        """
        if len(df) < self.trend_lookback_candles:
            return []

        trend_periods = []
        i = 0

        while i < len(df) - self.trend_lookback_candles:
            window = df.iloc[i : i + self.trend_lookback_candles]

            # Calculate price change over the window
            start_price = window.iloc[0]["close"]
            end_price = window.iloc[-1]["close"]
            price_change_pct = (end_price - start_price) / start_price

            # Check for significant trend
            if abs(price_change_pct) >= self.trend_threshold_percent:
                trend_type = "uptrend" if price_change_pct > 0 else "downtrend"

                # Extend the trend period if consecutive windows continue the trend
                trend_start = i
                trend_end = i + self.trend_lookback_candles

                # Look ahead to extend trend
                j = i + self.trend_lookback_candles
                while j < len(df) - self.trend_lookback_candles:
                    next_window = df.iloc[j : j + self.trend_lookback_candles]
                    next_change = (
                        next_window.iloc[-1]["close"] - next_window.iloc[0]["close"]
                    ) / next_window.iloc[0]["close"]

                    # Continue trend if same direction and significant
                    if (
                        (
                            (trend_type == "uptrend" and next_change > 0)
                            or (trend_type == "downtrend" and next_change < 0)
                        )
                        and abs(next_change) >= self.trend_threshold_percent * 0.5
                    ):  # Reduced threshold for continuation
                        trend_end = j + self.trend_lookback_candles
                        j += self.trend_lookback_candles
                    else:
                        break

                trend_periods.append((trend_start, trend_end, trend_type))
                i = trend_end
            else:
                i += 1

        return trend_periods

    def _create_volume_profile_for_trend(
        self, df: pd.DataFrame, start_idx: int, end_idx: int
    ) -> Optional[Dict[str, float]]:
        """
        Create volume profile for a specific trend period.
        """
        if end_idx - start_idx < 10:
            return None

        trend_df = df.iloc[start_idx:end_idx]

        # Simple volume profile - find price levels with highest volume
        price_volume = {}

        for _, candle in trend_df.iterrows():
            # Use close price as representative price for volume
            price = round(candle["close"], 6)  # Round to avoid floating point issues
            volume = candle["volume"]

            if price not in price_volume:
                price_volume[price] = 0
            price_volume[price] += volume

        if not price_volume:
            return None

        # Find POC (price with maximum volume)
        poc_price = max(price_volume.keys(), key=lambda p: price_volume[p])
        poc_volume = price_volume[poc_price]

        # Calculate value area (70% of total volume around POC)
        total_volume = sum(price_volume.values())
        target_volume = total_volume * 0.7

        # Sort prices by volume descending
        sorted_prices = sorted(
            price_volume.keys(), key=lambda p: price_volume[p], reverse=True
        )

        # Build value area around POC
        va_prices = [poc_price]
        va_volume = poc_volume

        # Add prices above and below POC until we reach 70% of volume
        above_prices = [p for p in sorted_prices if p > poc_price]
        below_prices = [p for p in sorted_prices if p < poc_price]

        # Add above POC first
        for price in above_prices:
            if va_volume >= target_volume:
                break
            va_prices.append(price)
            va_volume += price_volume[price]

        # Add below POC
        for price in below_prices:
            if va_volume >= target_volume:
                break
            va_prices.append(price)
            va_volume += price_volume[price]

        val_price = min(va_prices) if va_prices else poc_price
        vah_price = max(va_prices) if va_prices else poc_price

        return {
            "poc": poc_price,
            "val": val_price,
            "vah": vah_price,
            "volume": total_volume,
            "trend_period_length": end_idx - start_idx,
        }

    def _update_trend_levels(self, symbol: str, df: pd.DataFrame) -> None:
        """
        Update trend-based levels for a symbol.
        """
        if symbol not in self.trend_levels:
            self.trend_levels[symbol] = {"uptrend_levels": [], "downtrend_levels": []}

        # Identify trend periods
        trend_periods = self._identify_trend_periods(df)

        # Create volume profiles for each trend period
        for start_idx, end_idx, trend_type in trend_periods:
            profile = self._create_volume_profile_for_trend(df, start_idx, end_idx)

            if profile:
                level_data = {
                    "poc": profile["poc"],
                    "val": profile["val"],
                    "vah": profile["vah"],
                    "start_idx": start_idx,
                    "end_idx": end_idx,
                    "trend_type": trend_type,
                }

                if trend_type == "uptrend":
                    self.trend_levels[symbol]["uptrend_levels"].append(level_data)
                else:
                    self.trend_levels[symbol]["downtrend_levels"].append(level_data)

        # Keep only recent levels (avoid too many levels)
        for trend_type in ["uptrend_levels", "downtrend_levels"]:
            levels = self.trend_levels[symbol][trend_type]
            if len(levels) > 5:  # Keep max 5 levels per trend type
                # Sort by recency (higher end_idx = more recent)
                levels.sort(key=lambda x: x["end_idx"], reverse=True)
                self.trend_levels[symbol][trend_type] = levels[:5]

    def _check_price_approaching_level(
        self, current_price: float, level_price: float, recent_prices: np.ndarray
    ) -> bool:
        """
        Check if price is approaching a level (within touch distance).
        """
        if (
            abs(current_price - level_price)
            > self.touch_tolerance_percent * level_price
        ):
            return False

        return True

    def _confirm_level_rejection(
        self,
        current_price: float,
        level_price: float,
        recent_prices: np.ndarray,
        approach_direction: str,
    ) -> bool:
        """
        Confirm that price has been rejected at the level (failed to go further).
        This provides entry confirmation - we only enter after seeing rejection.
        """
        if len(recent_prices) < 5:
            return False

        # Check recent price action around the level
        recent_high = max(recent_prices[-5:])  # Last 5 prices
        recent_low = min(recent_prices[-5:])

        if approach_direction == "from_above":
            # For LONG entries (price came from above)
            # Price should have touched near the level and then reversed upward
            level_tolerance = level_price * (1 + self.touch_tolerance_percent)

            # Check if price touched the level zone
            touched_level = recent_low <= level_tolerance

            # Check if price reversed (current price > recent low, meaning it bounced)
            if (
                touched_level and current_price > recent_low * 1.001
            ):  # Small bounce confirmation
                return True

        elif approach_direction == "from_below":
            # For SHORT entries (price came from below)
            # Price should have touched near the level and then reversed downward
            level_tolerance = level_price * (1 - self.touch_tolerance_percent)

            # Check if price touched the level zone
            touched_level = recent_high >= level_tolerance

            # Check if price reversed (current price < recent high, meaning it rejected)
            if (
                touched_level and current_price < recent_high * 0.999
            ):  # Small rejection confirmation
                return True

        return False

    def _get_approach_direction(
        self, current_price: float, level_price: float, recent_prices: np.ndarray
    ) -> str:
        """
        Determine if price came from above or below the level.
        """
        if len(recent_prices) < 5:
            return "unknown"

        # Look at recent prices to see approach direction
        recent_high = max(recent_prices)
        recent_low = min(recent_prices)

        # If recent high is significantly above level and current price is near level
        if recent_high > level_price * (
            1 + self.touch_tolerance_percent * 2
        ) and current_price <= level_price * (1 + self.touch_tolerance_percent):
            return "from_above"

        # If recent low is significantly below level and current price is near level
        if recent_low < level_price * (
            1 - self.touch_tolerance_percent * 2
        ) and current_price >= level_price * (1 - self.touch_tolerance_percent):
            return "from_below"

        return "unknown"

    def _calculate_stop_loss_for_touch(
        self, direction: str, entry_price: float, touched_level: float
    ) -> Optional[float]:
        """Calculate stop loss for touch-based entries."""
        if direction == "long":
            # For LONG: stop loss below touched level
            stop_loss = touched_level * (1 - self.stop_loss_buffer_percent)
        elif direction == "short":
            # For SHORT: stop loss above touched level
            stop_loss = touched_level * (1 + self.stop_loss_buffer_percent)
        else:
            return None

        # Ensure minimum distance from entry
        min_distance = entry_price * 0.001  # 0.1%
        if abs(entry_price - stop_loss) < min_distance:
            if direction == "long":
                stop_loss = entry_price * (1 - self.stop_loss_buffer_percent)
            else:
                stop_loss = entry_price * (1 + self.stop_loss_buffer_percent)

        return stop_loss

    def _calculate_take_profit_for_touch(
        self, direction: str, entry_price: float, touched_level: float
    ) -> Optional[float]:
        """Calculate take profit for touch-based entries."""
        if direction == "long":
            # For LONG: target above touched level
            take_profit = touched_level * (1 + self.take_profit_buffer_percent)
        elif direction == "short":
            # For SHORT: target below touched level
            take_profit = touched_level * (1 - self.take_profit_buffer_percent)
        else:
            return None

        # Ensure minimum reward
        min_reward = abs(entry_price - touched_level) * 1.5
        current_reward = abs(take_profit - entry_price)

        if current_reward < min_reward:
            if direction == "long":
                take_profit = entry_price + min_reward
            else:
                take_profit = entry_price - min_reward

        return take_profit

    async def initialize_pivot_points(self, symbols: list) -> None:
        """
        Initialize pivot points for all symbols.
        Trend Volume Profile strategy doesn't use pivot points, but keep for compatibility.
        """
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
        Generate Trend-Based Volume Profile signal.

        Simple algorithm:
        1. Check if price is moving towards any trend-based value area
        2. If price came from above and touches VAL/VAH/POC → LONG
        3. If price came from below and touches VAL/VAH/POC → SHORT
        4. Enter immediately at current price on touch

        Args:
            symbol: Trading symbol
            df_analysis: 1m candles for analysis
            df_1m: 1-minute candles for execution
            df_profile: Optional (ignored)
            timestamp: Optional datetime for backtesting

        Returns:
            Signal dict or None
        """
        self.logger.debug(f"[{symbol}] 📊 Starting Trend Volume Profile analysis")

        # Use df_1m for everything
        df_master = df_1m if df_1m is not None and len(df_1m) > 0 else df_analysis

        if df_master is None or len(df_master) < 50:
            self.logger.debug(f"[{symbol}] Insufficient data")
            return None

        # Get current price
        current_price = await get_price_cache().get_price(symbol)
        if not current_price:
            self.logger.debug(f"[{symbol}] No current price available")
            return None

        # Update trend levels for this symbol
        self._update_trend_levels(symbol, df_master)

        # Get recent prices for approach analysis
        recent_prices = np.array(df_master["close"].tail(10).values, dtype=float)

        # Check all trend levels for touch opportunities
        all_levels = []
        all_levels.extend(self.trend_levels.get(symbol, {}).get("uptrend_levels", []))
        all_levels.extend(self.trend_levels.get(symbol, {}).get("downtrend_levels", []))

        for level_data in all_levels:
            level_prices = [level_data["poc"], level_data["val"], level_data["vah"]]

            for level_price in level_prices:
                # First check: Is price approaching/touching this level?
                if not self._check_price_approaching_level(
                    current_price, level_price, recent_prices
                ):
                    continue

                # Second check: Get approach direction
                approach_direction = self._get_approach_direction(
                    current_price, level_price, recent_prices
                )
                if approach_direction == "unknown":
                    continue

                # Third check: CONFIRMATION - Has price been rejected at this level?
                if not self._confirm_level_rejection(
                    current_price, level_price, recent_prices, approach_direction
                ):
                    # Price is touching but hasn't shown rejection yet - wait for confirmation
                    self.logger.debug(
                        f"[{symbol}] 👀 TOUCH DETECTED but waiting for rejection confirmation: "
                        f"{approach_direction} approach to {level_price:.8f}, current={current_price:.8f}"
                    )
                    continue

                # All conditions met - price touched level AND showed rejection
                if approach_direction == "from_above":
                    direction = "long"  # Rejection from above = LONG signal
                elif approach_direction == "from_below":
                    direction = "short"  # Rejection from below = SHORT signal
                else:
                    continue

                self.logger.debug(
                    f"[{symbol}] 🎯🎯 CONFIRMED REJECTION: {direction.upper()} @ {current_price:.8f} "
                    f"(rejected at {level_price:.8f} after {approach_direction} approach)"
                )

                # Calculate stop loss and take profit
                stop_loss = self._calculate_stop_loss_for_touch(
                    direction, current_price, level_price
                )
                take_profit = self._calculate_take_profit_for_touch(
                    direction, current_price, level_price
                )

                if stop_loss is None or take_profit is None:
                    continue

                # Validate risk-reward
                risk = abs(current_price - stop_loss)
                reward = abs(take_profit - current_price)
                rr_ratio = reward / risk if risk > 0 else 0

                if rr_ratio < 1.0 or rr_ratio > self.max_risk_reward_ratio:
                    continue

                # Generate signal
                signal_data = {
                    "symbol": symbol,
                    "side": direction,
                    "entry_price": current_price,
                    "stop_loss": stop_loss,
                    "take_profit": take_profit,
                    "confidence": 0.8,
                    "reason": f"Trend Volume Touch {direction.upper()}: {approach_direction} approach to {level_price:.8f}",
                    "market_state": {
                        "approach_direction": approach_direction,
                        "touched_level": level_price,
                        "trend_type": level_data["trend_type"],
                    },
                    "location": {
                        "entry_price": current_price,
                        "touched_level": level_price,
                        "stop_loss": stop_loss,
                        "take_profit": take_profit,
                    },
                    "session": "trend_volume",
                    "signal_type": "trend_volume_touch",
                    "timestamp": timestamp or datetime.now(),
                    "timeframe": "1m",
                    "risk_reward_ratio": rr_ratio,
                }

                self.logger.info(
                    f"[{symbol}] 🎯🎯🎯 TREND VOLUME SIGNAL: {direction.upper()} @ {current_price:.8f} "
                    f"(touched {level_price:.8f} from {approach_direction}, "
                    f"SL: {stop_loss:.8f}, TP: {take_profit:.8f}, RR: {rr_ratio:.2f})"
                )

                return signal_data

        self.logger.debug(f"[{symbol}] No touch opportunities found")
        return None


# Maintain backward compatibility - main.py imports AggressiveScalpingStrategy
AggressiveScalpingStrategy = TrendVolumeProfileStrategy

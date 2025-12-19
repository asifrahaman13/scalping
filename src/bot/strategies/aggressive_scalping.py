"""
Aggressive 5-Minute Scalping Strategy

Based on Fabio Valentino's world-class scalping strategy:
- 5 minutes for analysis (breakout detection)
- 1 minute for execution (entry timing)
- Volume profile for location (LVNs, POC, Value Area)
- Order flow for aggression detection (big orders)
- Market state: balanced vs imbalanced (out of balance)

Key Rules:
1. Only trade when market is OUT OF BALANCE
2. Wait for breakout candle on 5min timeframe
3. Enter on 1min when aggression appears (big orders)
4. Stop loss: Above/below the big sell/buy aggression
5. Target: Previous balance area (POC)
6. Session: New York preferred, London for mean reversion
"""

import pandas as pd
import asyncio
from typing import Dict, List, Optional, Callable, Awaitable
from datetime import datetime, time, timedelta
import logging

from bot.indicators.volume_profile import VolumeProfile
from bot.indicators.order_flow import OrderFlowAnalyzer


class AggressiveScalpingStrategy:
    """
    Aggressive 5-minute scalping strategy implementation.

    Strategy Steps:
    1. Market State: Check if out of balance (imbalanced)
    2. Location: Use volume profile to find swing points and LVNs
    3. Trigger: Wait for aggression (big orders) on 1min timeframe
    4. Entry: Enter when breakout confirmed with aggression
    5. Stop Loss: Above/below big order aggression level
    6. Target: Previous balance area (POC)
    """

    def __init__(self, config: dict, logger: Optional[logging.Logger] = None):
        """
        Initialize the aggressive scalping strategy.

        Args:
            config: Bot configuration dict
            logger: Optional logger instance
        """
        self.config = config
        self.logger = logger or logging.getLogger(__name__)

        # Strategy config
        strategy_config = config.get("strategy", {}).get("aggressive_scalping", {})
        self.enabled = strategy_config.get("enabled", True)
        self.min_confidence = strategy_config.get("min_confidence", 0.7)
        self.vwap_min_distance_percent = strategy_config.get(
            "vwap_min_distance_percent", 0.001
        )

        # Reversal confirmation settings
        reversal_config = strategy_config.get("reversal_confirmation", {})
        self.reversal_confirmation_enabled = reversal_config.get("enabled", True)
        self.reversal_lookback_candles = reversal_config.get("lookback_candles", 3)
        self.reversal_min_ratio = reversal_config.get("min_reversal_ratio", 0.6)
        self.reversal_min_candle_body_percent = reversal_config.get(
            "min_candle_body_percent", 0.1
        )
        self.reversal_price_trend_bonus = reversal_config.get("price_trend_bonus", 0.2)
        self.reversal_price_trend_penalty = reversal_config.get(
            "price_trend_penalty", 0.3
        )

        # Strong candle criteria
        self.require_strong_candles = reversal_config.get(
            "require_strong_candles", True
        )
        self.strong_candle_multiplier = reversal_config.get(
            "strong_candle_multiplier", 1.2
        )
        self.strong_volume_multiplier = reversal_config.get(
            "strong_volume_multiplier", 1.1
        )
        self.min_strong_candles_count = reversal_config.get(
            "min_strong_candles_count", 1
        )

        # Reversal monitoring
        self.enable_reversal_monitoring = reversal_config.get(
            "enable_reversal_monitoring", True
        )
        self.reversal_monitoring_minutes = reversal_config.get(
            "reversal_monitoring_minutes", 5
        )
        self.reversal_check_interval_seconds = reversal_config.get(
            "reversal_check_interval_seconds", 5
        )

        # Continuation confirmation settings
        continuation_config = strategy_config.get("continuation_confirmation", {})
        self.continuation_confirmation_enabled = continuation_config.get(
            "enabled", True
        )
        self.continuation_lookback_candles = continuation_config.get(
            "lookback_candles", 3
        )
        self.continuation_min_ratio = continuation_config.get(
            "min_continuation_ratio", 0.6
        )
        self.continuation_min_candle_body_percent = continuation_config.get(
            "min_candle_body_percent", 0.1
        )
        self.continuation_price_trend_bonus = continuation_config.get(
            "price_trend_bonus", 0.2
        )
        self.continuation_price_trend_penalty = continuation_config.get(
            "price_trend_penalty", 0.3
        )

        # Continuation strong candle criteria
        self.continuation_require_strong_candles = continuation_config.get(
            "require_strong_candles", True
        )
        self.continuation_strong_candle_multiplier = continuation_config.get(
            "strong_candle_multiplier", 1.2
        )
        self.continuation_strong_volume_multiplier = continuation_config.get(
            "strong_volume_multiplier", 1.1
        )
        self.continuation_min_strong_candles_count = continuation_config.get(
            "min_strong_candles_count", 1
        )

        # Timeframe config
        self.analysis_timeframe = strategy_config.get(
            "analysis_timeframe", "5m"
        )  # For breakout detection
        self.execution_timeframe = strategy_config.get(
            "execution_timeframe", "1m"
        )  # For entry timing
        self.profile_timeframe = strategy_config.get(
            "profile_timeframe", "5m"
        )  # For volume profile computation

        # Risk limits from config (for TP/SL validation)
        risk_config = config.get("risk_management", {})
        self.tp_min_percent = risk_config.get("tp_min_percent", 0.01)  # 1% minimum
        self.tp_max_percent = risk_config.get("tp_max_percent", 0.05)  # 5% maximum
        self.sl_max_percent = risk_config.get("sl_max_percent", 0.01)  # 1% maximum
        self.risk_reward_ratio = risk_config.get(
            "risk_reward_ratio", 2.0
        )  # Minimum RR ratio

        # Breakout detection thresholds
        self.breakout_size_multiplier = strategy_config.get(
            "breakout_size_multiplier", 1.2
        )  # Candle size multiplier
        self.breakout_volume_multiplier = strategy_config.get(
            "breakout_volume_multiplier", 1.2
        )  # Volume multiplier

        # Market state buffer (for out of balance detection)
        self.out_of_balance_buffer = strategy_config.get(
            "out_of_balance_buffer", 0.002
        )  # 0.2% buffer by default

        # Volume profile
        self.volume_profile = VolumeProfile(
            window=strategy_config.get("profile_window", 240),
            bins=strategy_config.get("profile_bins", 24),
            logger=self.logger,
        )

        # Order flow analyzer
        self.order_flow = OrderFlowAnalyzer(
            london_filter=strategy_config.get("london_filter", 20),
            new_york_filter=strategy_config.get("new_york_filter", 30),
            logger=self.logger,
        )

        # Session times (UTC)
        self.new_york_open = time(12, 00)  # 9:30 AM EST = 1:30 PM UTC
        self.new_york_close = time(23, 59)  # 4:00 PM EST = 8:00 PM UTC
        self.london_open = time(0, 0)  # 8:00 AM GMT = 8:00 AM UTC
        self.london_close = time(11, 59)  # 4:30 PM GMT = 4:30 PM UTC

        # Reversal monitoring tracking
        self.monitored_symbols = {}  # symbol -> {'start_time': datetime, 'signal_data': dict, 'direction': str}
        self.monitoring_task = None  # Async task for background monitoring
        self.data_fetcher_callback = None  # Callback to fetch fresh 1m data

    def _get_current_session(self, timestamp: Optional[datetime] = None) -> str:
        """Determine current trading session.

        Args:
            timestamp: Optional datetime to check session for (for backtesting).
                       If None, uses current UTC time.
        """
        if timestamp is not None:
            now = timestamp.time()
        else:
            now = datetime.utcnow().time()

        if self.new_york_open <= now <= self.new_york_close:
            return "new_york"
        elif self.london_open <= now <= self.london_close:
            return "london"
        else:
            return "off_hours"

    def _is_valid_session(self, timestamp: Optional[datetime] = None) -> bool:
        """Check if current time is within valid trading session.

        Args:
            timestamp: Optional datetime to check session for (for backtesting).
                       If None, uses current UTC time.
        """
        session = self._get_current_session(timestamp)
        return session in ["new_york", "london"]

    def analyze_market_state(
        self,
        df_5m: pd.DataFrame,
        df_1m: pd.DataFrame,
        df_profile: Optional[pd.DataFrame] = None,
    ) -> Dict[str, any]:  # pyright: ignore[reportGeneralTypeIssues]
        """
        Analyze market state using simple VWAP-based direction.

        Args:
            df_5m: 5-minute candles for analysis
            df_1m: 1-minute candles for execution (with VWAP)
            df_profile: Optional profile timeframe candles (if None, uses df_5m)

        Returns:
            Dict with market state analysis
        """
        if len(df_5m) < 50 or len(df_1m) < 20:
            return {
                "is_imbalanced": False,
                "direction": None,
                "confidence": 0.0,
                "profile": None,
            }

        # Use profile timeframe dataframe if provided, otherwise use df_5m
        profile_df = df_profile if df_profile is not None else df_5m

        if len(profile_df) < 50:
            return {
                "is_imbalanced": False,
                "direction": None,
                "confidence": 0.0,
                "profile": None,
            }

        # Compute volume profile using configured timeframe
        profile = self.volume_profile.compute(profile_df)
        if not profile:
            return {
                "is_imbalanced": False,
                "direction": None,
                "confidence": 0.0,
                "profile": profile,
            }

        # Check if price is out of balance (outside value area)
        current_price = profile_df.iloc[-1]["close"]
        is_out_of_balance = self.volume_profile.is_out_of_balance(
            current_price, profile, buffer=self.out_of_balance_buffer
        )

        # Initialize variables
        direction = None
        is_imbalanced = is_out_of_balance  # Use the actual imbalance check

        # SIMPLE VWAP-BASED DIRECTION: Check VWAP vs current price with minimum distance requirement

        if "vwap" in df_1m.columns and not df_1m.empty:
            current_vwap = df_1m.iloc[-1]["vwap"]
            vwap_distance_pct = abs(current_vwap - current_price) / current_price

            # Check if VWAP distance meets minimum requirement
            if vwap_distance_pct >= self.vwap_min_distance_percent:
                if current_vwap > current_price:
                    direction = "long"  # VWAP significantly above price = bullish (buy)
                elif current_vwap < current_price:
                    direction = (
                        "short"  # VWAP significantly below price = bearish (sell)
                    )
            else:
                self.logger.debug(
                    f"[{self.__class__.__name__}] VWAP distance {vwap_distance_pct:.4f} "
                    f"below minimum {self.vwap_min_distance_percent:.4f}"
                )
        # If VWAP distance doesn't meet requirement or VWAP not available, no direction (neutral)

        # Calculate confidence - simplified for VWAP strategy
        confidence = 0.8 if direction else 0.0

        return {
            "is_imbalanced": is_imbalanced,
            "direction": direction,
            "confidence": confidence,
            "profile": profile,
            "current_price": current_price,
        }

    def find_entry_location(
        self,
        df_5m: pd.DataFrame,
        direction: str,
        profile: Dict[str, any],  # pyright: ignore[reportGeneralTypeIssues]
        df_profile: Optional[pd.DataFrame] = None,
    ) -> Dict[str, any]:  # pyright: ignore[reportGeneralTypeIssues]
        """
        Find entry location using volume profile (LVNs, swing points).

        Args:
            df_5m: 5-minute candles (for swing points)
            direction: 'long' or 'short'
            profile: Volume profile data
            df_profile: Optional profile timeframe candles (if None, uses df_5m)

        Returns:
            Dict with entry location details
        """
        if not profile:
            return {
                "entry_price": None,
                "stop_loss": None,
                "take_profit": None,
                "lvns": [],
            }

        # Use profile timeframe for current price if available
        profile_df = df_profile if df_profile is not None else df_5m
        current_price = profile_df.iloc[-1]["close"]
        lvns = profile.get("lvns", [])
        poc = profile.get("poc", current_price)
        val_low = profile.get("value_area_low", current_price)
        val_high = profile.get("value_area_high", current_price)

        # Find swing points
        swings = self.order_flow.find_swing_points(df_5m, lookback=20)

        # Determine entry location based on direction
        entry_price = None
        stop_loss = None
        take_profit = None

        if direction == "long":
            # For long: enter near LVN or value area low
            if lvns:
                # Use LVN closest to current price but below
                valid_lvns = [lvn for lvn in lvns if lvn < current_price]
                if valid_lvns:
                    entry_price = max(valid_lvns)
                else:
                    entry_price = val_low
            else:
                entry_price = val_low

            # Stop loss: below the entry (use swing low or 0.5% below)
            if swings["swing_lows"]:
                stop_loss = min(swings["swing_lows"])
            else:
                stop_loss = entry_price * 0.995  # 0.5% below

            # Ensure SL doesn't exceed maximum
            max_sl_price = entry_price * (1 - self.sl_max_percent)
            if stop_loss < max_sl_price:
                stop_loss = max_sl_price

            # Take profit: Previous POC or value area high
            # Ensure TP is always above entry price and meets minimum requirement
            if poc > entry_price:
                take_profit = poc
            elif val_high > entry_price:
                take_profit = val_high
            else:
                # Fallback: use minimum TP above entry
                take_profit = entry_price * (1 + self.tp_min_percent)

            # CRITICAL FIX: For long trades, TP must be ABOVE entry price
            # If volume profile gives TP below entry, override with minimum required
            if take_profit <= entry_price:
                take_profit = entry_price * (1 + self.tp_min_percent)

            # Ensure TP meets minimum requirement (at least tp_min_percent above entry)
            min_tp_price = entry_price * (1 + self.tp_min_percent)
            if take_profit < min_tp_price:
                take_profit = min_tp_price

            # Ensure TP doesn't exceed maximum
            max_tp_price = entry_price * (1 + self.tp_max_percent)
            if take_profit > max_tp_price:
                take_profit = max_tp_price

            # CRITICAL: Ensure minimum risk-reward ratio is met
            sl_distance = entry_price - stop_loss  # positive for long
            required_tp_distance = sl_distance * self.risk_reward_ratio
            min_tp_price_for_rr = entry_price + required_tp_distance

            if take_profit < min_tp_price_for_rr:
                self.logger.debug(
                    f"[{direction.upper()}] Adjusting TP from {take_profit:.6f} to {min_tp_price_for_rr:.6f} "
                    f"to meet RR ratio {self.risk_reward_ratio:.1f} (SL distance: {sl_distance:.6f})"
                )
                take_profit = min_tp_price_for_rr
                # Ensure we don't exceed maximum TP even after RR adjustment
                if take_profit > max_tp_price:
                    take_profit = max_tp_price

        elif direction == "short":
            # For short: enter near LVN or value area high
            if lvns:
                # Use LVN closest to current price but above
                valid_lvns = [lvn for lvn in lvns if lvn > current_price]
                if valid_lvns:
                    entry_price = min(valid_lvns)
                else:
                    entry_price = val_high
            else:
                entry_price = val_high

            # Stop loss: above the entry (use swing high or 0.5% above)
            if swings["swing_highs"]:
                stop_loss = max(swings["swing_highs"])
            else:
                stop_loss = entry_price * 1.005  # 0.5% above

            # Ensure SL doesn't exceed maximum
            min_sl_price = entry_price * (1 + self.sl_max_percent)
            if stop_loss > min_sl_price:
                stop_loss = min_sl_price

            # Take profit: Previous POC or value area low
            # Ensure TP is always below entry price and meets minimum requirement
            if poc < entry_price:
                take_profit = poc
            elif val_low < entry_price:
                take_profit = val_low
            else:
                # Fallback: use minimum TP below entry
                take_profit = entry_price * (1 - self.tp_min_percent)

            # CRITICAL FIX: For short trades, TP must be BELOW entry price
            # If volume profile gives TP above entry, override with minimum required
            if take_profit >= entry_price:
                take_profit = entry_price * (1 - self.tp_min_percent)

            # Ensure TP meets minimum requirement (at least tp_min_percent below entry)
            # For short: TP must be at least tp_min_percent BELOW entry
            min_tp_price = entry_price * (1 - self.tp_min_percent)
            if take_profit > min_tp_price:
                take_profit = min_tp_price

            # Ensure TP doesn't exceed maximum (but can't be too far below)
            max_tp_price = entry_price * (1 - self.tp_max_percent)
            if take_profit < max_tp_price:
                take_profit = max_tp_price

            # CRITICAL: Ensure minimum risk-reward ratio is met
            sl_distance = stop_loss - entry_price  # positive for short
            required_tp_distance = sl_distance * self.risk_reward_ratio
            max_tp_price_for_rr = entry_price - required_tp_distance

            if take_profit > max_tp_price_for_rr:
                self.logger.debug(
                    f"[{direction.upper()}] Adjusting TP from {take_profit:.6f} to {max_tp_price_for_rr:.6f} "
                    f"to meet RR ratio {self.risk_reward_ratio:.1f} (SL distance: {sl_distance:.6f})"
                )
                take_profit = max_tp_price_for_rr
                # Ensure we don't go below maximum TP distance even after RR adjustment
                if take_profit < max_tp_price:
                    take_profit = max_tp_price

        return {
            "entry_price": entry_price,
            "stop_loss": stop_loss,
            "take_profit": take_profit,
            "lvns": lvns,
            "poc": poc,
            "value_area": (val_low, val_high),
        }

    def detect_breakout(self, df_5m: pd.DataFrame, direction: str) -> Dict[str, any]:  # pyright: ignore[reportGeneralTypeIssues]
        """
        Detect breakout candle on 5-minute timeframe.

        Args:
            df_5m: 5-minute candles
            direction: Expected direction ('long' or 'short')

        Returns:
            Dict with breakout detection results
        """
        if len(df_5m) < 10:
            return {
                "has_breakout": False,
                "breakout_price": None,
                "confidence": 0.0,
            }

        # Get recent candles
        recent = df_5m.tail(10).copy()
        latest = recent.iloc[-1]

        # Calculate average candle size
        recent["candle_size"] = abs(recent["close"] - recent["open"])
        avg_candle_size = recent["candle_size"].mean()

        # Check for breakout
        has_breakout = False
        breakout_price = None
        confidence = 0.0

        if direction == "long":
            # Long breakout: strong bullish candle
            candle_size = latest["close"] - latest["open"]
            volume_ratio = (
                latest["volume"] / recent["volume"].mean()
                if recent["volume"].mean() > 0
                else 0
            )
            size_ratio = candle_size / avg_candle_size if avg_candle_size > 0 else 0

            if (
                candle_size > avg_candle_size * self.breakout_size_multiplier
                and latest["close"] > latest["open"]
                and volume_ratio > self.breakout_volume_multiplier
            ):
                has_breakout = True
                breakout_price = latest["close"]
                confidence = min(
                    size_ratio * 0.3 + volume_ratio * 0.2,
                    1.0,
                )

        elif direction == "short":
            # Short breakout: strong bearish candle
            candle_size = latest["open"] - latest["close"]
            volume_ratio = (
                latest["volume"] / recent["volume"].mean()
                if recent["volume"].mean() > 0
                else 0
            )
            size_ratio = candle_size / avg_candle_size if avg_candle_size > 0 else 0

            if (
                candle_size > avg_candle_size * self.breakout_size_multiplier
                and latest["close"] < latest["open"]
                and volume_ratio > self.breakout_volume_multiplier
            ):
                has_breakout = True
                breakout_price = latest["close"]
                confidence = min(
                    size_ratio * 0.3 + volume_ratio * 0.2,
                    1.0,
                )

        return {
            "has_breakout": has_breakout,
            "breakout_price": breakout_price,
            "confidence": confidence,
        }

    def _is_strong_candle(
        self, candle: pd.Series, avg_candle_size: float, avg_volume: float
    ) -> bool:
        """
        Determine if a candle is strong enough for reversal confirmation.

        Args:
            candle: Single candle data
            avg_candle_size: Average candle body size for comparison
            avg_volume: Average volume for comparison

        Returns:
            True if candle meets strong criteria, False otherwise
        """
        candle_body = abs(candle["close"] - candle["open"])

        # Check candle body size
        body_strong = candle_body >= (avg_candle_size * self.strong_candle_multiplier)

        # Check volume if available
        volume_strong = True
        if "volume" in candle.index and avg_volume > 0:
            volume_strong = candle["volume"] >= (
                avg_volume * self.strong_volume_multiplier
            )

        return body_strong and volume_strong

    def detect_reversal_confirmation(
        self,
        df_1m: pd.DataFrame,
        direction: str,
        lookback_candles: int = 3,
        symbol: str = "",
    ) -> Dict[str, any]:  # pyright: ignore[reportGeneralTypeIssues]
        """
        Detect if reversal is confirmed by checking recent candles.

        For SHORT trades: Wait for candles to start turning red (bearish)
        For LONG trades: Wait for candles to start turning green (bullish)

        Args:
            df_1m: 1-minute candles for confirmation
            direction: Expected direction ('long' or 'short')
            lookback_candles: How many recent candles to analyze

        Returns:
            Dict with reversal confirmation results
        """
        if len(df_1m) < lookback_candles + 2:
            return {
                "is_confirmed": False,
                "confidence": 0.0,
                "reason": "insufficient_data",
            }

        # Get recent candles
        recent = df_1m.tail(lookback_candles + 2).copy()

        # Calculate candle colors and sizes
        recent["is_green"] = recent["close"] > recent["open"]
        recent["is_red"] = recent["close"] < recent["open"]
        recent["candle_size"] = abs(recent["close"] - recent["open"])
        avg_candle_size = recent["candle_size"].mean()
        avg_volume = recent["volume"].mean() if "volume" in recent.columns else 0

        # Get the most recent candles (exclude current forming candle)
        analysis_candles = recent.iloc[:-1]

        # Filter candles by minimum body size for more aggressive pattern detection
        current_price = analysis_candles.iloc[-1][
            "close"
        ]  # Use last candle's close as reference price
        min_body_size = current_price * self.reversal_min_candle_body_percent
        valid_candles = analysis_candles[
            analysis_candles["candle_size"] >= min_body_size
        ].copy()

        # If we don't have enough valid candles, pattern cannot be confirmed
        if len(valid_candles) < lookback_candles:
            return {
                "is_confirmed": False,
                "confidence": 0.0,
                "reason": f"insufficient_valid_candles_{len(valid_candles)}/{lookback_candles}_min_body_{self.reversal_min_candle_body_percent * 100:.1f}%",
            }

        # Use only valid candles for analysis
        analysis_candles = valid_candles.tail(lookback_candles)

        # Identify strong candles if required
        if self.require_strong_candles:
            analysis_candles = analysis_candles.copy()
            analysis_candles["is_strong"] = analysis_candles.apply(
                lambda row: self._is_strong_candle(row, avg_candle_size, avg_volume),  # pyright: ignore[reportArgumentType]
                axis=1,
            )

        is_confirmed = False
        confidence = 0.0
        reason = "no_reversal_detected"

        if direction == "short":
            # For SHORT: Look for recent candles turning red (bearish reversal)
            recent_candles = analysis_candles.tail(lookback_candles)
            recent_red_candles = recent_candles["is_red"].sum()

            # Require majority of recent candles to be red
            red_ratio = recent_red_candles / lookback_candles

            if red_ratio >= self.reversal_min_ratio:  # Basic reversal criteria met
                # Check for strong candles if enabled
                strong_candle_condition = False
                red_strong_candles = 0

                if self.require_strong_candles:
                    red_strong_candles = recent_candles[
                        recent_candles["is_red"] & recent_candles["is_strong"]
                    ].shape[0]

                    # Condition 1: At least minimum number of strong candles
                    if red_strong_candles >= self.min_strong_candles_count:
                        strong_candle_condition = True

                # Condition 2: Basic reversal pattern (always available when ratio is met)
                basic_reversal_condition = True  # We already passed the red_ratio check

                # Confirm if either condition is met (OR logic)
                if strong_candle_condition or basic_reversal_condition:
                    is_confirmed = True

                    if strong_candle_condition:
                        # Strong candle confirmation - higher confidence
                        confidence = min(
                            red_ratio * 1.2, 1.0
                        )  # Boost confidence for strong candles
                        reason = f"strong_bearish_reversal_{red_strong_candles}/{recent_red_candles}_strong_red_candles"
                    else:
                        # Basic reversal confirmation
                        confidence = min(red_ratio, 1.0)
                        reason = f"bearish_reversal_confirmed_{recent_red_candles}/{lookback_candles}_red_candles"

                # Extra confirmation: Check if price is moving down (only if confirmed)
                if is_confirmed:
                    recent_prices = recent_candles["close"].values
                    if len(recent_prices) >= 2:
                        price_trend = recent_prices[-1] - recent_prices[0]
                        if price_trend < 0:  # Price is declining
                            confidence = min(
                                confidence + self.reversal_price_trend_bonus, 1.0
                            )
                        elif (
                            price_trend > avg_candle_size * 0.5
                        ):  # Price still rising significantly
                            confidence *= (
                                1 - self.reversal_price_trend_penalty
                            )  # Reduce confidence
            else:
                reason = f"insufficient_bearish_candles_{recent_red_candles}/{lookback_candles}_red"

        elif direction == "long":
            # For LONG: Look for recent candles turning green (bullish reversal)
            recent_candles = analysis_candles.tail(lookback_candles)
            recent_green_candles = recent_candles["is_green"].sum()

            # Require majority of recent candles to be green
            green_ratio = recent_green_candles / lookback_candles

            if green_ratio >= self.reversal_min_ratio:  # Basic reversal criteria met
                # Check for strong candles if enabled
                strong_candle_condition = False
                green_strong_candles = 0

                if self.require_strong_candles:
                    green_strong_candles = recent_candles[
                        recent_candles["is_green"] & recent_candles["is_strong"]
                    ].shape[0]

                    # Condition 1: At least minimum number of strong candles
                    if green_strong_candles >= self.min_strong_candles_count:
                        strong_candle_condition = True

                # Condition 2: Basic reversal pattern (always available when ratio is met)
                basic_reversal_condition = (
                    True  # We already passed the green_ratio check
                )

                # Confirm if either condition is met (OR logic)
                if strong_candle_condition or basic_reversal_condition:
                    is_confirmed = True

                    if strong_candle_condition:
                        # Strong candle confirmation - higher confidence
                        confidence = min(
                            green_ratio * 1.2, 1.0
                        )  # Boost confidence for strong candles
                        reason = (
                            f"strong_bullish_reversal_{green_strong_candles}/"
                            f"{recent_green_candles}_strong_green_candles"
                        )
                    else:
                        # Basic reversal confirmation
                        confidence = min(green_ratio, 1.0)
                        reason = f"bullish_reversal_confirmed_{recent_green_candles}/{lookback_candles}_green_candles"

                # Extra confirmation: Check if price is moving up (only if confirmed)
                if is_confirmed:
                    recent_prices = recent_candles["close"].values
                    if len(recent_prices) >= 2:
                        price_trend = recent_prices[-1] - recent_prices[0]
                        if price_trend > 0:  # Price is rising
                            confidence = min(
                                confidence + self.reversal_price_trend_bonus, 1.0
                            )
                        elif (
                            price_trend < -avg_candle_size * 0.5
                        ):  # Price still falling significantly
                            confidence *= (
                                1 - self.reversal_price_trend_penalty
                            )  # Reduce confidence
            else:
                reason = f"insufficient_bullish_candles_{recent_green_candles}/{lookback_candles}_green"

        symbol_prefix = f"[{symbol}] " if symbol else ""
        self.logger.info(
            f"{symbol_prefix}[{self.__class__.__name__}] Reversal confirmation for {direction.upper()}: "
            f"confirmed={is_confirmed}, confidence={confidence:.2f}, reason={reason}"
        )

        return {
            "is_confirmed": is_confirmed,
            "confidence": confidence,
            "reason": reason,
        }

    def detect_continuation_confirmation(
        self,
        df_1m: pd.DataFrame,
        direction: str,
        lookback_candles: int = 3,
        symbol: str = "",
    ) -> Dict[str, any]:  # pyright: ignore[reportGeneralTypeIssues]
        """
        Detect if trend continuation is confirmed by checking recent candles.

        For SHORT trades: Wait for candles to continue bearish trend (red candles)
        For LONG trades: Wait for candles to continue bullish trend (green candles)

        Args:
            df_1m: 1-minute candles for confirmation
            direction: Expected direction ('long' or 'short')
            lookback_candles: How many recent candles to analyze

        Returns:
            Dict with continuation confirmation results
        """
        if len(df_1m) < lookback_candles + 2:
            return {
                "is_confirmed": False,
                "confidence": 0.0,
                "reason": "insufficient_data",
            }

        # Get recent candles
        recent = df_1m.tail(lookback_candles + 2).copy()

        # Calculate candle colors and sizes
        recent["is_green"] = recent["close"] > recent["open"]
        recent["is_red"] = recent["close"] < recent["open"]
        recent["candle_size"] = abs(recent["close"] - recent["open"])
        avg_candle_size = recent["candle_size"].mean()
        avg_volume = recent["volume"].mean() if "volume" in recent.columns else 0

        # Get the most recent candles (exclude current forming candle)
        analysis_candles = recent.iloc[:-1]

        # Filter candles by minimum body size for more aggressive pattern detection
        current_price = analysis_candles.iloc[-1][
            "close"
        ]  # Use last candle's close as reference price
        min_body_size = current_price * self.continuation_min_candle_body_percent
        valid_candles = analysis_candles[
            analysis_candles["candle_size"] >= min_body_size
        ].copy()

        # If we don't have enough valid candles, pattern cannot be confirmed
        if len(valid_candles) < lookback_candles:
            return {
                "is_confirmed": False,
                "confidence": 0.0,
                "reason": f"insufficient_valid_candles_{len(valid_candles)}/{lookback_candles}_min_body_{self.continuation_min_candle_body_percent * 100:.1f}%",
            }

        # Use only valid candles for analysis
        analysis_candles = valid_candles.tail(lookback_candles)

        # Identify strong candles if required
        if self.continuation_require_strong_candles:
            analysis_candles = analysis_candles.copy()
            analysis_candles["is_strong"] = analysis_candles.apply(
                lambda row: self._is_strong_candle_continuation(
                    row,
                    avg_candle_size,  # pyright: ignore[reportArgumentType]
                    avg_volume,  # pyright: ignore[reportArgumentType]
                ),
                axis=1,
            )

        is_confirmed = False
        confidence = 0.0
        reason = "no_continuation_detected"

        if direction == "short":
            # For SHORT: Look for recent candles continuing bearish trend (red candles)
            recent_candles = analysis_candles.tail(lookback_candles)
            recent_red_candles = recent_candles["is_red"].sum()

            # Require majority of recent candles to be red
            red_ratio = recent_red_candles / lookback_candles

            if (
                red_ratio >= self.continuation_min_ratio
            ):  # Basic continuation criteria met
                # Check for strong candles if enabled
                strong_candle_condition = False
                red_strong_candles = 0

                if self.continuation_require_strong_candles:
                    red_strong_candles = recent_candles[
                        recent_candles["is_red"] & recent_candles["is_strong"]
                    ].shape[0]

                    # Condition 1: At least minimum number of strong candles
                    if red_strong_candles >= self.continuation_min_strong_candles_count:
                        strong_candle_condition = True

                # Condition 2: Basic continuation pattern (always available when ratio is met)
                basic_continuation_condition = (
                    True  # We already passed the red_ratio check
                )

                # Confirm if either condition is met (OR logic)
                if strong_candle_condition or basic_continuation_condition:
                    is_confirmed = True

                    if strong_candle_condition:
                        # Strong candle continuation - higher confidence
                        confidence = min(
                            red_ratio * 1.2, 1.0
                        )  # Boost confidence for strong candles
                        reason = f"strong_bearish_continuation_{red_strong_candles}/{recent_red_candles}_strong_red_candles"
                    else:
                        # Basic continuation confirmation
                        confidence = min(red_ratio, 1.0)
                        reason = f"bearish_continuation_confirmed_{recent_red_candles}/{lookback_candles}_red_candles"

                # Extra confirmation: Check if price is moving down (only if confirmed)
                if is_confirmed:
                    recent_prices = recent_candles["close"].values
                    if len(recent_prices) >= 2:
                        price_trend = recent_prices[-1] - recent_prices[0]
                        if price_trend < 0:  # Price is declining
                            confidence = min(
                                confidence + self.continuation_price_trend_bonus, 1.0
                            )
                        elif (
                            price_trend > avg_candle_size * 0.5
                        ):  # Price still rising significantly
                            confidence *= (
                                1 - self.continuation_price_trend_penalty
                            )  # Reduce confidence
            else:
                reason = f"insufficient_bearish_continuation_{recent_red_candles}/{lookback_candles}_red"

        elif direction == "long":
            # For LONG: Look for recent candles continuing bullish trend (green candles)
            recent_candles = analysis_candles.tail(lookback_candles)
            recent_green_candles = recent_candles["is_green"].sum()

            # Require majority of recent candles to be green
            green_ratio = recent_green_candles / lookback_candles

            if (
                green_ratio >= self.continuation_min_ratio
            ):  # Basic continuation criteria met
                # Check for strong candles if enabled
                strong_candle_condition = False
                green_strong_candles = 0

                if self.continuation_require_strong_candles:
                    green_strong_candles = recent_candles[
                        recent_candles["is_green"] & recent_candles["is_strong"]
                    ].shape[0]

                    # Condition 1: At least minimum number of strong candles
                    if (
                        green_strong_candles
                        >= self.continuation_min_strong_candles_count
                    ):
                        strong_candle_condition = True

                # Condition 2: Basic continuation pattern (always available when ratio is met)
                basic_continuation_condition = (
                    True  # We already passed the green_ratio check
                )

                # Confirm if either condition is met (OR logic)
                if strong_candle_condition or basic_continuation_condition:
                    is_confirmed = True

                    if strong_candle_condition:
                        # Strong candle continuation - higher confidence
                        confidence = min(
                            green_ratio * 1.2, 1.0
                        )  # Boost confidence for strong candles
                        reason = f"strong_bullish_continuation_{green_strong_candles}/{recent_green_candles}_strong_green_candles"
                    else:
                        # Basic continuation confirmation
                        confidence = min(green_ratio, 1.0)
                        reason = f"bullish_continuation_confirmed_{recent_green_candles}/{lookback_candles}_green_candles"

                # Extra confirmation: Check if price is moving up (only if confirmed)
                if is_confirmed:
                    recent_prices = recent_candles["close"].values
                    if len(recent_prices) >= 2:
                        price_trend = recent_prices[-1] - recent_prices[0]
                        if price_trend > 0:  # Price is rising
                            confidence = min(
                                confidence + self.continuation_price_trend_bonus, 1.0
                            )
                        elif (
                            price_trend < -avg_candle_size * 0.5
                        ):  # Price still falling significantly
                            confidence *= (
                                1 - self.continuation_price_trend_penalty
                            )  # Reduce confidence
            else:
                reason = f"insufficient_bullish_continuation_{recent_green_candles}/{lookback_candles}_green"

        symbol_prefix = f"[{symbol}] " if symbol else ""
        self.logger.info(
            f"{symbol_prefix}[{self.__class__.__name__}] Continuation confirmation for {direction.upper()}: "
            f"confirmed={is_confirmed}, confidence={confidence:.2f}, reason={reason}"
        )

        return {
            "is_confirmed": is_confirmed,
            "confidence": confidence,
            "reason": reason,
        }

    def _is_strong_candle_continuation(
        self, candle: pd.Series, avg_candle_size: float, avg_volume: float
    ) -> bool:
        """
        Determine if a candle is strong enough for continuation confirmation.

        Args:
            candle: Single candle data
            avg_candle_size: Average candle body size for comparison
            avg_volume: Average volume for comparison

        Returns:
            True if candle meets strong criteria, False otherwise
        """
        candle_body = abs(candle["close"] - candle["open"])

        # Check candle body size
        body_strong = candle_body >= (
            avg_candle_size * self.continuation_strong_candle_multiplier
        )

        # Check volume if available
        volume_strong = True
        if "volume" in candle.index and avg_volume > 0:
            volume_strong = candle["volume"] >= (
                avg_volume * self.continuation_strong_volume_multiplier
            )

        return body_strong and volume_strong

    def set_data_fetcher(
        self, callback: Callable[[str], Awaitable[Optional[pd.DataFrame]]]
    ):
        """
        Set the callback function for fetching fresh 1-minute candle data.

        Args:
            callback: Async function that takes a symbol string and returns pd.DataFrame with 1m candles, or None if failed
        """
        self.data_fetcher_callback = callback

    async def run_async_monitoring(self):
        """
        Run background monitoring for reversal confirmation.
        This should be called as an async task by the main bot.

        Example usage in main bot:
        ```python
        # Set data fetcher
        strategy.set_data_fetcher(async def fetch_1m_data(symbol): return await api.get_klines(symbol, '1m'))

        # Start monitoring task
        monitoring_task = asyncio.create_task(strategy.run_async_monitoring())

        # In main loop, get confirmed signals
        confirmed_signals = await strategy.check_monitored_symbols_async()
        for signal in confirmed_signals:
            await execute_trade(signal)
        ```
        """
        if not self.data_fetcher_callback:
            self.logger.error("❌ No data fetcher callback set for async monitoring")
            return

        self.logger.info(
            f"🔄 Starting async reversal monitoring (check every {self.reversal_check_interval_seconds}s)"
        )

        while True:
            try:
                # Log that async task is running
                self.logger.debug(
                    f"🔄 Async monitoring task running - checking {len(self.monitored_symbols)} monitored symbols"
                )

                # Just monitor - don't process signals (main loop will handle execution)
                await asyncio.sleep(self.reversal_check_interval_seconds)

            except Exception as e:
                self.logger.error(f"❌ Error in async monitoring task: {e}")
                await asyncio.sleep(self.reversal_check_interval_seconds)

    def start_reversal_monitoring(self, symbol: str, direction: str, signal_data: dict):
        """
        Start monitoring a symbol for reversal confirmation.

        Args:
            symbol: Trading symbol
            direction: 'long' or 'short'
            signal_data: Complete signal data from generate_signal
        """
        from datetime import datetime

        monitoring_end_time = datetime.now() + timedelta(
            minutes=self.reversal_monitoring_minutes
        )

        self.monitored_symbols[symbol] = {
            "start_time": datetime.now(),
            "end_time": monitoring_end_time,
            "direction": direction,
            "signal_data": signal_data,
            "monitoring_minutes": self.reversal_monitoring_minutes,
        }

        self.logger.info(
            f"👀 Started monitoring {symbol} for {direction.upper()} reversal confirmation "
            f"(window: {self.reversal_monitoring_minutes}min until {monitoring_end_time.strftime('%H:%M:%S')})"
        )

    def check_monitored_symbols(self, df_1m_current: pd.DataFrame) -> List[dict]:
        """
        Check all monitored symbols for reversal confirmation.

        Args:
            df_1m_current: Current 1-minute candles for all symbols

        Returns:
            List of confirmed signals ready for execution
        """
        from datetime import datetime

        confirmed_signals = []
        expired_symbols = []

        current_time = datetime.now()

        for symbol, monitoring_data in list(self.monitored_symbols.items()):
            # Check if monitoring window has expired
            if current_time > monitoring_data["end_time"]:
                self.logger.debug(
                    f"⏰ Monitoring window expired for {symbol} {monitoring_data['direction'].upper()} "
                    f"(no reversal confirmation within {monitoring_data['monitoring_minutes']}min)"
                )
                expired_symbols.append(symbol)
                continue

            # Get current 1m data for this symbol (assuming df_1m_current contains data for all symbols)
            # For now, we'll use the same df_1m that was passed during signal generation
            # In a real implementation, you'd need to fetch fresh 1m data for each symbol

            try:
                # Check for reversal confirmation using stored 1m data
                # Note: In production, you'd want fresh 1m data for each symbol
                stored_df_1m = monitoring_data["signal_data"].get("df_1m")
                if stored_df_1m is None or stored_df_1m.empty:
                    self.logger.debug(
                        f"No 1m data available for monitored symbol {symbol}"
                    )
                    continue

                # Check both reversal and continuation patterns
                reversal_check = self.detect_reversal_confirmation(
                    stored_df_1m,
                    monitoring_data["direction"],
                    self.reversal_lookback_candles,
                    symbol,
                )

                continuation_check = self.detect_continuation_confirmation(
                    stored_df_1m,
                    monitoring_data["direction"],
                    self.continuation_lookback_candles,
                    symbol,
                )

                # Signal is confirmed if either reversal OR continuation pattern is detected
                pattern_confirmed = (
                    reversal_check["is_confirmed"] or continuation_check["is_confirmed"]
                )

                if pattern_confirmed:
                    # Use the pattern with higher confidence
                    if reversal_check["confidence"] >= continuation_check["confidence"]:
                        final_check = reversal_check
                        pattern_type = "reversal"
                    else:
                        final_check = continuation_check
                        pattern_type = "continuation"

                    # Pattern confirmed! Create the final signal
                    signal_data = monitoring_data["signal_data"].copy()
                    signal_data["pattern_confidence"] = final_check["confidence"]
                    signal_data["pattern_reason"] = final_check["reason"]
                    signal_data["pattern_type"] = pattern_type
                    signal_data["monitoring_duration_minutes"] = (
                        current_time - monitoring_data["start_time"]
                    ).total_seconds() / 60

                    confirmed_signals.append(signal_data)

                    self.logger.info(
                        f"🎯 REVERSAL CONFIRMED for {symbol} {monitoring_data['direction'].upper()}! "
                        f"Entry after {(current_time - monitoring_data['start_time']).total_seconds() / 60:.1f}min monitoring. "
                        f"Reason: {reversal_check['reason']}"
                    )

                    expired_symbols.append(symbol)
                else:
                    # Still monitoring - log occasionally (every 30 seconds)
                    time_elapsed = (
                        current_time - monitoring_data["start_time"]
                    ).total_seconds()
                    if int(time_elapsed) % 30 == 0 and time_elapsed > 30:
                        remaining_minutes = (
                            monitoring_data["end_time"] - current_time
                        ).total_seconds() / 60
                        self.logger.debug(
                            f"👀 Still monitoring {symbol} {monitoring_data['direction'].upper()} "
                            f"({remaining_minutes:.1f}min remaining, {time_elapsed / 60:.1f}min elapsed)"
                        )

            except Exception as e:
                self.logger.error(
                    f"❌ Error checking reversal for monitored symbol {symbol}: {e}"
                )
                expired_symbols.append(symbol)

        # Clean up expired symbols
        for symbol in expired_symbols:
            self.monitored_symbols.pop(symbol, None)

        return confirmed_signals

    async def check_monitored_symbols_async(self) -> List[dict]:
        """
        Async version that fetches fresh 1m data for each monitored symbol.
        """
        if not self.monitored_symbols or not self.data_fetcher_callback:
            return []

        confirmed_signals = []
        expired_symbols = []
        current_time = datetime.now()

        for symbol, monitoring_data in list(self.monitored_symbols.items()):
            # Check if monitoring window has expired
            if current_time > monitoring_data["end_time"]:
                time_elapsed = (
                    current_time - monitoring_data["start_time"]
                ).total_seconds() / 60
                self.logger.info(
                    f"⏰ [{symbol}] ASYNC MONITORING WINDOW EXPIRED for {monitoring_data['direction'].upper()} "
                    f"(monitored for {time_elapsed:.1f}min, no reversal confirmation detected). "
                    f"Signal opportunity LOST - stopping monitoring."
                )
                expired_symbols.append(symbol)
                continue

            try:
                # Fetch fresh 1m data for this symbol
                fresh_df_1m = await self.data_fetcher_callback(symbol)

                if fresh_df_1m is None or fresh_df_1m.empty:
                    self.logger.debug(
                        f"No fresh 1m data available for monitored symbol {symbol}"
                    )
                    continue

                # Check both reversal and continuation patterns
                reversal_check = self.detect_reversal_confirmation(
                    fresh_df_1m,
                    monitoring_data["direction"],
                    self.reversal_lookback_candles,
                    symbol,
                )

                continuation_check = self.detect_continuation_confirmation(
                    fresh_df_1m,
                    monitoring_data["direction"],
                    self.continuation_lookback_candles,
                    symbol,
                )

                # Calculate timing info
                time_elapsed = (
                    current_time - monitoring_data["start_time"]
                ).total_seconds() / 60
                remaining_minutes = (
                    monitoring_data["end_time"] - current_time
                ).total_seconds() / 60

                # Log monitoring status at each check interval (async version)
                self.logger.info(
                    f"🔄 [ASYNC] [{symbol}] Check #{int(time_elapsed * 60 / self.reversal_check_interval_seconds) + 1} "
                    f"({time_elapsed:.1f}min elapsed, {remaining_minutes:.1f}min remaining): "
                    f"rev_confirmed={reversal_check['is_confirmed']}, rev_conf={reversal_check['confidence']:.2f}, "
                    f"cont_confirmed={continuation_check['is_confirmed']}, cont_conf={continuation_check['confidence']:.2f}"
                )

                # Signal is confirmed if either reversal OR continuation pattern is detected
                pattern_confirmed = (
                    reversal_check["is_confirmed"] or continuation_check["is_confirmed"]
                )

                if pattern_confirmed:
                    # Use the pattern with higher confidence
                    if reversal_check["confidence"] >= continuation_check["confidence"]:
                        final_check = reversal_check
                        pattern_type = "reversal"
                        pattern_name = "REVERSAL"
                    else:
                        final_check = continuation_check
                        pattern_type = "continuation"
                        pattern_name = "CONTINUATION"

                    # Pattern confirmed! Complete the signal generation
                    self.logger.info(
                        f"🎯 ASYNC {pattern_name} CONFIRMED for {symbol} {monitoring_data['direction'].upper()}! "
                        f"Monitoring duration: {(current_time - monitoring_data['start_time']).total_seconds() / 60:.1f}min, "
                        f"reason: {final_check['reason']}"
                    )

                    # Complete signal generation using the monitoring data
                    location = monitoring_data["signal_data"].get("location")
                    if not location:
                        # We need 5m data for location finding - this might be a limitation
                        # For now, we'll use a basic location
                        self.logger.warning(
                            f"No location data available for {symbol}, using basic entry"
                        )
                        continue

                    # Create the final signal using the stored monitoring data
                    signal = self._create_signal_from_monitoring(
                        symbol,
                        monitoring_data["direction"],
                        monitoring_data["signal_data"],
                        location,
                        fresh_df_1m,
                        final_check,
                        pattern_type,
                    )

                    if signal:
                        confirmed_signals.append(signal)
                        expired_symbols.append(symbol)

            except Exception as e:
                self.logger.error(f"❌ Error checking async reversal for {symbol}: {e}")
                expired_symbols.append(symbol)

        # Clean up expired symbols
        for symbol in expired_symbols:
            self.monitored_symbols.pop(symbol, None)

        return confirmed_signals

    def _create_signal_from_monitoring(
        self,
        symbol: str,
        direction: str,
        signal_data: dict,
        location: dict,
        df_1m: pd.DataFrame,
        pattern_check: dict,
        pattern_type: str = "reversal",
    ) -> dict | None:
        """
        Create a complete signal from monitoring data.
        """
        try:
            # Use location data from monitoring setup
            entry_price = location.get("entry_price", df_1m.iloc[-1]["close"])
            stop_loss = location.get(
                "stop_loss", entry_price * (0.995 if direction == "long" else 1.005)
            )
            take_profit = location.get(
                "take_profit", entry_price * (1.005 if direction == "long" else 0.995)
            )

            # Adjust for risk-reward ratio
            sl_distance = abs(stop_loss - entry_price)
            if direction == "long":
                required_tp_distance = sl_distance * self.risk_reward_ratio
                min_tp_price_for_rr = entry_price + required_tp_distance
                if take_profit < min_tp_price_for_rr:
                    take_profit = min_tp_price_for_rr
                    max_tp_price = entry_price * (1 + self.tp_max_percent)
                    if take_profit > max_tp_price:
                        take_profit = max_tp_price
            else:  # short
                required_tp_distance = sl_distance * self.risk_reward_ratio
                max_tp_price_for_rr = entry_price - required_tp_distance
                if take_profit > max_tp_price_for_rr:
                    take_profit = max_tp_price_for_rr
                    max_tp_price = entry_price * (1 - self.tp_max_percent)
                    if take_profit < max_tp_price:
                        take_profit = max_tp_price

            signal = {
                "symbol": symbol,
                "side": direction,
                "entry_price": entry_price,
                "stop_loss": stop_loss,
                "take_profit": take_profit,
                "confidence": pattern_check["confidence"],
                "strategy": "aggressive_scalping",
                "timeframe_analysis": self.analysis_timeframe,
                "timeframe_execution": self.execution_timeframe,
                "session": signal_data.get("session", "unknown"),
                "pattern_confirmed": True,
                "pattern_reason": pattern_check["reason"],
                "pattern_type": pattern_type,
                "monitoring_duration_minutes": (
                    datetime.now() - signal_data.get("monitoring_start", datetime.now())
                ).total_seconds()
                / 60,
            }

            return signal

        except Exception as e:
            self.logger.error(
                f"Error creating signal from monitoring for {symbol}: {e}"
            )
            return None

    def _complete_signal_generation(
        self,
        symbol: str,
        direction: str,
        market_state: dict,
        location: dict,
        df_5m: pd.DataFrame,
        df_1m: pd.DataFrame,
        pattern_check: dict,
        session: str,
        pattern_type: str = "reversal",
    ) -> dict | None:
        """
        Complete the signal generation process after reversal confirmation.

        Args:
            symbol: Trading symbol
            direction: 'long' or 'short'
            market_state: Market state analysis results
            location: Entry location data
            df_5m: 5-minute candles
            df_1m: 1-minute candles
            reversal_check: Reversal confirmation results
            session: Trading session

        Returns:
            Complete signal dictionary
        """
        # Step 3: Simplified breakout check for VWAP strategy
        latest = df_5m.iloc[-1]
        recent = df_5m.tail(10)
        avg_candle_size = abs(recent["close"] - recent["open"]).mean()
        current_candle_size = abs(latest["close"] - latest["open"])

        # Simplified: just require some minimum candle size
        has_breakout = current_candle_size > avg_candle_size * 0.5

        if not has_breakout:
            self.logger.debug(
                f"[{symbol}] ❌ Insufficient price movement ({direction.upper()}): "
                f"candle_size={current_candle_size:.4f} (need >{avg_candle_size * 0.5:.4f})"
            )
            return None

        # Step 4: Simplified aggression check for VWAP strategy
        trigger = {
            "has_trigger": True,
            "trigger_price": market_state[
                "current_price"
            ],  # Use current price as entry
            "confidence": 0.6,
            "aggression": {"big_orders": []},  # Empty list so the check doesn't fail
        }

        # Calculate final confidence
        final_confidence = pattern_check["confidence"]  # Use pattern confidence
        if final_confidence < self.min_confidence:
            return None

        # Use trigger price as entry
        original_entry = location["entry_price"]
        trigger_price = trigger["trigger_price"]
        entry_price = trigger_price or original_entry
        stop_loss = location["stop_loss"]
        take_profit = location["take_profit"]

        # If entry price changed, adjust TP proportionally
        if trigger_price and trigger_price != original_entry:
            tp_offset = take_profit - original_entry
            take_profit = entry_price + tp_offset

        # Adjust stop loss based on aggression level
        if trigger["aggression"]["big_orders"]:
            last_order = trigger["aggression"]["big_orders"][-1]
            if direction == "long":
                if last_order["side"] == "sell":
                    stop_loss = min(stop_loss, last_order["price"] * 0.998)
            else:  # short
                if last_order["side"] == "buy":
                    stop_loss = max(stop_loss, last_order["price"] * 1.002)

        # Re-apply maximum stop loss cap
        if direction == "long":
            max_sl_price = entry_price * (1 - self.sl_max_percent)
            if stop_loss < max_sl_price:
                stop_loss = max_sl_price
        else:  # short
            min_sl_price = entry_price * (1 + self.sl_max_percent)
            if stop_loss > min_sl_price:
                stop_loss = min_sl_price

        # Adjust take profit based on final stop loss for risk-reward ratio
        sl_distance = abs(stop_loss - entry_price)
        if direction == "long":
            required_tp_distance = sl_distance * self.risk_reward_ratio
            min_tp_price_for_rr = entry_price + required_tp_distance
            if take_profit < min_tp_price_for_rr:
                take_profit = min_tp_price_for_rr
                max_tp_price = entry_price * (1 + self.tp_max_percent)
                if take_profit > max_tp_price:
                    take_profit = max_tp_price
        else:  # short
            required_tp_distance = sl_distance * self.risk_reward_ratio
            max_tp_price_for_rr = entry_price - required_tp_distance
            if take_profit > max_tp_price_for_rr:
                take_profit = max_tp_price_for_rr
                max_tp_price = entry_price * (1 - self.tp_max_percent)
                if take_profit < max_tp_price:
                    take_profit = max_tp_price

        self.logger.info(
            f"[{symbol}] ✅ Signal generated: {direction.upper()} @ {entry_price:.4f} "
            f"SL={stop_loss:.4f} TP={take_profit:.4f} Confidence={final_confidence:.2f} "
            f"({pattern_type}: {pattern_check['reason']})"
        )

        signal = {
            "symbol": symbol,
            "side": direction,
            "entry_price": entry_price,
            "stop_loss": stop_loss,
            "take_profit": take_profit,
            "confidence": final_confidence,
            "strategy": "aggressive_scalping",
            "timeframe_analysis": self.analysis_timeframe,
            "timeframe_execution": self.execution_timeframe,
            "session": session,
            "pattern_confirmed": True,
            "pattern_reason": pattern_check["reason"],
            "pattern_type": pattern_type,
        }

        # Clean up monitoring
        self.monitored_symbols.pop(symbol, None)

        return signal

    def get_pending_signals(self, df_1m_current: pd.DataFrame) -> List[dict]:
        """
        Get any signals that have been confirmed during reversal monitoring.

        Args:
            df_1m_current: Current 1-minute candles for reversal checking

        Returns:
            List of confirmed signals ready for execution
        """
        if not self.monitored_symbols:
            return []

        confirmed_signals = self.check_monitored_symbols(df_1m_current)
        return confirmed_signals

    def check_aggression_trigger(
        self, df_1m: pd.DataFrame, direction: str, session: str = "new_york"
    ) -> Dict[str, any]:  # pyright: ignore[reportGeneralTypeIssues]
        """
        Check for aggression trigger on 1-minute timeframe (big orders).

        Args:
            df_1m: 1-minute candles
            direction: Expected direction ('long' or 'short')
            session: Trading session ('london' or 'new_york')

        Returns:
            Dict with aggression trigger results
        """
        if len(df_1m) < 10:
            return {
                "has_trigger": False,
                "trigger_price": None,
                "confidence": 0.0,
            }

        # Detect aggression
        aggression = self.order_flow.detect_aggression(
            df_1m, session=session, lookback=10
        )

        has_trigger = False
        trigger_price = None
        confidence = 0.0

        if direction == "long" and aggression["buy_aggression"]:
            has_trigger = True
            trigger_price = df_1m.iloc[-1]["close"]
            confidence = aggression["aggression_level"] / 100.0

        elif direction == "short" and aggression["sell_aggression"]:
            has_trigger = True
            trigger_price = df_1m.iloc[-1]["close"]
            confidence = aggression["aggression_level"] / 100.0

        return {
            "has_trigger": has_trigger,
            "trigger_price": trigger_price,
            "confidence": confidence,
            "aggression": aggression,
        }

    def generate_signal(
        self,
        symbol: str,
        df_5m: pd.DataFrame,
        df_1m: pd.DataFrame,
        df_profile: Optional[pd.DataFrame] = None,
        timestamp: Optional[datetime] = None,
    ) -> Optional[Dict[str, any]]:  # pyright: ignore[reportGeneralTypeIssues]
        """
        Generate trading signal based on aggressive scalping strategy.

        Args:
            symbol: Trading symbol
            df_5m: 5-minute candles for analysis
            df_1m: 1-minute candles for execution
            df_profile: Optional profile timeframe candles (if None, uses df_5m)
            timestamp: Optional datetime to check session for (for backtesting).
                       If None, uses current UTC time.

        Returns:
            Signal dict with entry details or None
        """
        if not self.enabled:
            return None

        # Check session
        if not self._is_valid_session(timestamp):
            self.logger.debug(f"[{symbol}] Outside trading session")
            return None

        session = self._get_current_session(timestamp)

        # Check if this symbol is being monitored for reversal confirmation
        if symbol in self.monitored_symbols:
            monitoring_data = self.monitored_symbols[symbol]

            # Check if monitoring window has expired
            if datetime.now() > monitoring_data["end_time"]:
                time_elapsed = (
                    datetime.now() - monitoring_data["start_time"]
                ).total_seconds() / 60
                self.logger.info(
                    f"⏰ [{symbol}] MONITORING WINDOW EXPIRED for {monitoring_data['direction'].upper()} "
                    f"(monitored for {time_elapsed:.1f}min, no reversal confirmation detected). "
                    f"Signal opportunity LOST - removing from monitoring."
                )
                self.monitored_symbols.pop(symbol, None)
            else:
                # Check both reversal and continuation patterns
                reversal_check = self.detect_reversal_confirmation(
                    df_1m,
                    monitoring_data["direction"],
                    self.reversal_lookback_candles,
                    symbol,
                )

                continuation_check = self.detect_continuation_confirmation(
                    df_1m,
                    monitoring_data["direction"],
                    self.continuation_lookback_candles,
                    symbol,
                )

                # Calculate timing info
                time_elapsed = (
                    datetime.now() - monitoring_data["start_time"]
                ).total_seconds() / 60
                remaining_minutes = (
                    monitoring_data["end_time"] - datetime.now()
                ).total_seconds() / 60

                # Log monitoring status at each check interval
                self.logger.info(
                    f"🔍 [ASYNC] [{symbol}] Monitoring check #{int(time_elapsed * 60 / self.reversal_check_interval_seconds) + 1} "
                    f"({time_elapsed:.1f}min elapsed, {remaining_minutes:.1f}min remaining): "
                    f"rev_confirmed={reversal_check['is_confirmed']}, rev_conf={reversal_check['confidence']:.2f}, "
                    f"cont_confirmed={continuation_check['is_confirmed']}, cont_conf={continuation_check['confidence']:.2f}"
                )

                # Signal is confirmed if either reversal OR continuation pattern is detected
                pattern_confirmed = (
                    reversal_check["is_confirmed"] or continuation_check["is_confirmed"]
                )

                if pattern_confirmed:
                    # Use the pattern with higher confidence
                    if reversal_check["confidence"] >= continuation_check["confidence"]:
                        final_check = reversal_check
                        pattern_type = "reversal"
                        pattern_name = "REVERSAL"
                    else:
                        final_check = continuation_check
                        pattern_type = "continuation"
                        pattern_name = "CONTINUATION"

                    # Pattern confirmed! Complete the signal generation
                    self.logger.info(
                        f"🎯 {pattern_name} CONFIRMED for monitored {symbol} {monitoring_data['direction'].upper()}! "
                        f"Entry after monitoring for {(datetime.now() - monitoring_data['start_time']).total_seconds() / 60:.1f}min. "
                        f"Reason: {final_check['reason']}"
                    )

                    # Get the stored signal data and complete it
                    signal_data = monitoring_data["signal_data"]
                    direction = monitoring_data["direction"]

                    # Find entry location (if not already done)
                    if not signal_data.get("location"):
                        location = self.find_entry_location(
                            df_5m,
                            direction,
                            signal_data["market_state"]["profile"],
                            df_profile,
                        )
                        signal_data["location"] = location

                    if (
                        not signal_data["location"]
                        or not signal_data["location"]["entry_price"]
                    ):
                        self.logger.debug(
                            f"[{symbol}] No valid entry location found during monitoring"
                        )
                        self.monitored_symbols.pop(symbol, None)
                        return None

                    # Complete the signal generation process
                    location = signal_data["location"]
                    if not location or not location.get("entry_price"):
                        # Find entry location if not already done
                        location = self.find_entry_location(
                            df_5m,
                            direction,
                            signal_data["market_state"]["profile"],
                            df_profile,
                        )

                    if not location or not location.get("entry_price"):
                        self.logger.debug(
                            f"[{symbol}] No valid entry location found during monitoring"
                        )
                        self.monitored_symbols.pop(symbol, None)
                        return None

                    # Complete signal generation
                    return self._complete_signal_generation(
                        symbol,
                        direction,
                        signal_data["market_state"],
                        location,
                        df_5m,
                        df_1m,
                        final_check,
                        session,
                        pattern_type,
                    )
                else:
                    # Still monitoring - don't generate new signal
                    time_elapsed = (
                        datetime.now() - monitoring_data["start_time"]
                    ).total_seconds() / 60
                    remaining_minutes = (
                        monitoring_data["end_time"] - datetime.now()
                    ).total_seconds() / 60

                    if int(time_elapsed * 60) % 30 == 0:  # Log every 30 seconds
                        self.logger.debug(
                            f"👀 Monitoring {symbol} {monitoring_data['direction'].upper()} "
                            f"({remaining_minutes:.1f}min remaining)"
                        )
                    return None

        # Continue with normal signal generation...

        # Step 1: Analyze market state
        market_state = self.analyze_market_state(df_5m, df_1m, df_profile)

        if not market_state["is_imbalanced"]:
            current_price = df_5m.iloc[-1]["close"]
            profile = market_state.get("profile")
            val_low = (
                profile.get("value_area_low", current_price)
                if profile
                else current_price
            )
            val_high = (
                profile.get("value_area_high", current_price)
                if profile
                else current_price
            )
            self.logger.debug(
                f"[{symbol}] ❌ Market is BALANCED (price {current_price:.4f} within VA [{val_low:.4f}, {val_high:.4f}]). "
                f"Waiting for OUT OF BALANCE condition. Confidence: {market_state['confidence']:.2f}"
            )
            return None

        direction = market_state["direction"]
        if not direction:
            self.logger.debug(f"[{symbol}] ❌ No clear direction detected")
            return None

        # Step 1.5: Handle reversal confirmation
        if self.reversal_confirmation_enabled:
            if self.enable_reversal_monitoring:
                # Start background monitoring instead of immediate check
                self.logger.info(
                    f"[{symbol}] 🎯 Signal detected for {direction.upper()} - starting {self.reversal_monitoring_minutes}min reversal monitoring"
                )

                # Find entry location before monitoring
                location = self.find_entry_location(
                    df_5m, direction, market_state["profile"], df_profile
                )

                # Prepare signal data for monitoring
                signal_data = {
                    "symbol": symbol,
                    "direction": direction,
                    "market_state": market_state,
                    "location": location,
                    "df_5m": df_5m,
                    "df_1m": df_1m,
                    "df_profile": df_profile,
                    "session": session,
                    "monitoring_start": datetime.now(),
                }

                # Start monitoring
                self.start_reversal_monitoring(symbol, direction, signal_data)

                # Don't return a signal yet - monitoring will handle it
                return None
            else:
                # Immediate reversal check (legacy behavior)
                reversal_check = self.detect_reversal_confirmation(
                    df_1m, direction, self.reversal_lookback_candles, symbol
                )

                if not reversal_check["is_confirmed"]:
                    self.logger.debug(
                        f"[{symbol}] ❌ Reversal not confirmed for {direction.upper()}: {reversal_check['reason']}"
                    )
                    return None

                self.logger.info(
                    f"[{symbol}] ✅ Reversal confirmed for {direction.upper()}: {reversal_check['reason']} "
                    f"(confidence: {reversal_check['confidence']:.2f})"
                )

                # Find entry location
                location = self.find_entry_location(
                    df_5m, direction, market_state["profile"], df_profile
                )

                if not location["entry_price"]:
                    self.logger.debug(
                        f"[{symbol}] ❌ No valid entry location found (no LVNs or value area)"
                    )
                    return None

                # Complete signal generation
                return self._complete_signal_generation(
                    symbol,
                    direction,
                    market_state,
                    location,
                    df_5m,
                    df_1m,
                    reversal_check,
                    session,
                    "reversal",
                )
        else:
            # Reversal confirmation disabled - proceed with basic signal generation
            # Create a dummy reversal_check for compatibility
            reversal_check = {
                "is_confirmed": True,
                "confidence": market_state["confidence"],
                "reason": "reversal_confirmation_disabled",
            }

            # Find entry location
            location = self.find_entry_location(
                df_5m, direction, market_state["profile"], df_profile
            )

            if not location["entry_price"]:
                self.logger.debug(
                    f"[{symbol}] ❌ No valid entry location found (no LVNs or value area)"
                )
                return None

            # Complete signal generation
            return self._complete_signal_generation(
                symbol,
                direction,
                market_state,
                location,
                df_5m,
                df_1m,
                reversal_check,
                session,
                "immediate",
            )

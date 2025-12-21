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
5. Target: Opposite side of balance (VAL/VAH) OR next HVN OR order-flow exhaustion
6. Session: New York preferred, London for mean reversion

Current Limitations (compared to pure Fabian):
- Entry timing: Uses candle-based approximations vs real tick/order book micro-conditions
- Order Flow: Uses volume expansion as delta proxy vs true order book delta
- Entry Triggers: Uses OHLCV patterns vs real absorption/delta stall detection
"""

import pandas as pd
from typing import Dict, Optional
from datetime import datetime, time, timezone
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

        # Fabian Scalping: No reversal/continuation confirmation needed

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
        self.stop_loss_percent = risk_config.get(
            "stop_loss_percent", 0.005
        )  # 0.5% stop loss
        self.take_profit_percent = risk_config.get(
            "take_profit_percent", 0.017
        )  # 1.7% take profit
        self.risk_reward_ratio = risk_config.get(
            "risk_reward_ratio", 0.2
        )  # Minimum RR ratio
        self.sl_min_percent = risk_config.get(
            "sl_min_percent", 0.0035
        )  # 0.35% minimum SL
        self.sl_max_percent = risk_config.get(
            "sl_max_percent", 0.035
        )  # 3.5% maximum SL
        self.tp_min_percent = risk_config.get(
            "tp_min_percent", 0.0035
        )  # 0.35% minimum TP
        self.tp_max_percent = risk_config.get(
            "tp_max_percent", 0.035
        )  # 3.5% maximum TP
        # RR range for warnings (soft limits)
        self.rr_min_ratio = risk_config.get(
            "rr_min_ratio", 0.5
        )  # Minimum acceptable RR
        self.rr_max_ratio = risk_config.get("rr_max_ratio", 1.2)  # Maximum preferred RR

        # Volume expansion threshold for breakout/initiative detection
        self.volume_expansion_multiplier = strategy_config.get(
            "volume_expansion_multiplier", 1.2
        )

        # Range expansion threshold for breakout detection (structure alternative)
        self.breakout_size_multiplier = strategy_config.get(
            "breakout_size_multiplier", 1.2
        )

        # Micro-condition settings for entry timing
        self.entry_zone_buffer_pct = strategy_config.get(
            "entry_zone_buffer_pct", 0.001
        )  # 0.1% buffer
        self.small_candle_threshold = strategy_config.get(
            "small_candle_threshold", 0.7
        )  # 70% of avg range
        self.require_micro_conditions = strategy_config.get(
            "require_micro_conditions", True
        )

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

    def _get_current_session(self, timestamp: Optional[datetime] = None) -> str:
        """Determine current trading session.

        Args:
            timestamp: Optional datetime to check session for (for backtesting).
                       If None, uses current UTC time.
        """
        if timestamp is not None:
            now = timestamp.time()
        else:
            now = datetime.now(timezone.utc).time()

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

        # Check if price is out of balance (Fabian strong imbalance criteria)
        current_price = profile_df.iloc[-1]["close"]
        val_high = profile.get("value_area_high", current_price)
        val_low = profile.get("value_area_low", current_price)

        # FABIAN IMBALANCE: Require at least 2 of 3 criteria
        recent_candles = df_5m.tail(5)

        # 1. Multiple closes outside VA
        closes_above_vah = sum(
            1 for _, candle in recent_candles.iterrows() if candle["close"] > val_high
        )
        closes_below_val = sum(
            1 for _, candle in recent_candles.iterrows() if candle["close"] < val_low
        )

        # 2. No responsive counterflow (price doesn't rotate back into value area)
        has_counterflow = False
        for _, candle in recent_candles.iterrows():
            if val_low <= candle["close"] <= val_high:
                has_counterflow = True
                break

        # 3. Delta expansion (increasing volume in breakout direction)
        # This would require order flow analysis - for now, use volume increase
        recent_volume = recent_candles["volume"].mean()
        older_volume = (
            df_5m.iloc[-10:-5]["volume"].mean() if len(df_5m) >= 10 else recent_volume
        )
        volume_expansion = (
            recent_volume > older_volume * self.volume_expansion_multiplier
            if older_volume > 0
            else False
        )

        # Fabian imbalance requires at least 2 of 3 criteria
        imbalance_criteria = [
            (
                closes_above_vah >= 2 or closes_below_val >= 2
            ),  # Multiple closes outside VA
            not has_counterflow,  # No counterflow
            volume_expansion,  # Delta expansion proxy
        ]

        is_imbalanced = sum(imbalance_criteria) >= 2

        # Initialize variables
        direction = None

        # FABIAN DIRECTION: Check if price has been ACCEPTED outside Value Area
        # Direction comes from price acceptance outside VA, not VWAP distance

        val_high = profile.get("value_area_high", current_price)
        val_low = profile.get("value_area_low", current_price)

        # Check recent candles for acceptance outside VA
        recent_candles = df_5m.tail(5)  # Check last 5 candles for acceptance
        closes_above_vah = sum(
            1 for _, candle in recent_candles.iterrows() if candle["close"] > val_high
        )
        closes_below_val = sum(
            1 for _, candle in recent_candles.iterrows() if candle["close"] < val_low
        )

        # Fabian direction: Price accepted outside VA (multiple closes + no rotation back)
        if closes_above_vah >= 2 and current_price > val_high:
            # Long: Price accepted above VAH (multiple closes above VAH, still above)
            direction = "long"
        elif closes_below_val >= 2 and current_price < val_low:
            # Short: Price accepted below VAL (multiple closes below VAL, still below)
            direction = "short"

        # VWAP can be secondary confirmation if available, but not the driver
        if direction and "vwap" in df_1m.columns and not df_1m.empty:
            current_vwap = df_1m.iloc[-1]["vwap"]
            if (direction == "long" and current_vwap > val_low) or (
                direction == "short" and current_vwap < val_high
            ):
                self.logger.debug(
                    f"[{self.__class__.__name__}] VWAP confirms {direction} direction"
                )
            # VWAP disagreement doesn't invalidate signal, just log it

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
        broken_level: Optional[float] = None,  # Which level was actually broken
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
            # FABIAN ENTRY: Pullback to the SPECIFIC level that was broken
            # Use the broken_level passed from detect_breakout(), not assumptions

            if broken_level is not None:
                # Use the actual broken level from breakout detection
                entry_price = broken_level
            else:
                # Fallback: Find the highest level that could have been broken
                # (VAH or LVN above VAH)
                potential_levels = [val_high] + [lvn for lvn in lvns if lvn > val_high]
                entry_price = max(potential_levels) if potential_levels else val_high

            # NOTE: Current implementation is "static" entry at broken level
            # True Fabian waits for: absorption at level, micro pullback with stalled delta,
            # or failed continuation candle (trap). This is a simplification due to
            # lack of real-time tick/order book data for precise entry timing.

            # Stop loss: below the entry (use swing low or config stop loss below)
            if swings["swing_lows"]:
                stop_loss = min(swings["swing_lows"])
            else:
                stop_loss = entry_price * (
                    1 - self.stop_loss_percent
                )  # Config stop loss below

            # Ensure SL doesn't exceed maximum
            max_sl_price = entry_price * (1 - self.sl_max_percent)
            if stop_loss < max_sl_price:
                stop_loss = max_sl_price

            # FABIAN TP: Structural exit at opposite side of balance
            # For long: Exit at VAL (opposite of breakout above VAH) or next HVN

            # Find structural exit levels
            potential_tp_levels = []

            # Primary: VAL (opposite side of balance from VAH breakout)
            if val_low > entry_price:
                potential_tp_levels.append(val_low)

            # Secondary: POC if it's above entry
            if poc > entry_price:
                potential_tp_levels.append(poc)

            # Tertiary: Next HVN above entry (LVNs above current level)
            hvns_above = [lvn for lvn in lvns if lvn > entry_price]
            if hvns_above:
                potential_tp_levels.append(min(hvns_above))  # Closest HVN above

            # Choose the closest structural level as TP
            if potential_tp_levels:
                take_profit = min(potential_tp_levels)
            else:
                # Fallback to minimum structural move
                take_profit = entry_price * (1 + self.tp_min_percent)

            # FABIAN: RR as soft filter only, don't force TP expansion
            # Let volume profile structure define TP, use RR as guideline
            sl_distance = entry_price - stop_loss  # positive for long

            # If TP is too close (RR < config minimum), log warning but don't force adjustment
            current_rr = (
                (take_profit - entry_price) / sl_distance if sl_distance > 0 else 0
            )
            if current_rr < self.rr_min_ratio:
                self.logger.debug(
                    f"[{direction.upper()}] Warning: TP gives RR {current_rr:.2f} (< {self.rr_min_ratio:.1f} minimum). "
                    f"Consider adjusting based on structure."
                )
                # Don't force adjustment - let structure decide

        elif direction == "short":
            # FABIAN ENTRY: Pullback to the SPECIFIC level that was broken
            # Use the broken_level passed from detect_breakout(), not assumptions

            if broken_level is not None:
                # Use the actual broken level from breakout detection
                entry_price = broken_level
            else:
                # Fallback: Find the lowest level that could have been broken
                # (VAL or LVN below VAL)
                potential_levels = [val_low] + [lvn for lvn in lvns if lvn < val_low]
                entry_price = min(potential_levels) if potential_levels else val_low

            # NOTE: Current implementation is "static" entry at broken level
            # True Fabian waits for: absorption at level, micro pullback with stalled delta,
            # or failed continuation candle (trap). This is a simplification due to
            # lack of real-time tick/order book data for precise entry timing.

            # Stop loss: above the entry (use swing high or config stop loss above)
            if swings["swing_highs"]:
                stop_loss = max(swings["swing_highs"])
            else:
                stop_loss = entry_price * (
                    1 + self.stop_loss_percent
                )  # Config stop loss above

            # Ensure SL doesn't exceed maximum
            min_sl_price = entry_price * (1 + self.sl_max_percent)
            if stop_loss > min_sl_price:
                stop_loss = min_sl_price

            # FABIAN TP: Structural exit at opposite side of balance
            # For short: Exit at VAH (opposite of breakout below VAL) or next HVN

            # Find structural exit levels
            potential_tp_levels = []

            # Primary: VAH (opposite side of balance from VAL breakout)
            if val_high < entry_price:
                potential_tp_levels.append(val_high)

            # Secondary: POC if it's below entry
            if poc < entry_price:
                potential_tp_levels.append(poc)

            # Tertiary: Next HVN below entry (LVNs below current level)
            hvns_below = [lvn for lvn in lvns if lvn < entry_price]
            if hvns_below:
                potential_tp_levels.append(max(hvns_below))  # Closest HVN below

            # Choose the closest structural level as TP
            if potential_tp_levels:
                take_profit = max(potential_tp_levels)
            else:
                # Fallback to minimum structural move
                take_profit = entry_price * (1 - self.tp_min_percent)

            # FABIAN: RR as soft filter only, don't force TP expansion
            # Let volume profile structure define TP, use RR as guideline
            sl_distance = stop_loss - entry_price  # positive for short

            # If TP is too close (RR < config minimum), log warning but don't force adjustment
            current_rr = (
                (entry_price - take_profit) / sl_distance if sl_distance > 0 else 0
            )
            if current_rr < self.rr_min_ratio:
                self.logger.debug(
                    f"[{direction.upper()}] Warning: TP gives RR {current_rr:.2f} (< {self.rr_min_ratio:.1f} minimum). "
                    f"Consider adjusting based on structure."
                )
                # Don't force adjustment - let structure decide

        return {
            "entry_price": entry_price,
            "stop_loss": stop_loss,
            "take_profit": take_profit,
            "lvns": lvns,
            "poc": poc,
            "value_area": (val_low, val_high),
        }

    def detect_breakout(
        self,
        df_5m: pd.DataFrame,
        direction: str,
        profile: Optional[Dict[str, any]] = None,  # pyright: ignore[reportGeneralTypeIssues]
    ) -> Dict[str, any]:  # pyright: ignore[reportGeneralTypeIssues]
        """
        Detect Fabian breakout: must occur from balance edge and break VAH/VAL/LVN.

        Args:
            df_5m: 5-minute candles
            direction: Expected direction ('long' or 'short')
            profile: Volume profile data for location-aware breakout

        Returns:
            Dict with breakout detection results
        """
        if len(df_5m) < 10 or not profile:
            return {
                "has_breakout": False,
                "breakout_price": None,
                "confidence": 0.0,
            }

        # Get volume profile levels
        val_high = profile.get("value_area_high", float("inf"))
        val_low = profile.get("value_area_low", 0)
        lvns = profile.get("lvns", [])

        # Get recent candles for breakout analysis
        recent = df_5m.tail(10).copy()
        latest = recent.iloc[-1]
        prev_candle = recent.iloc[-2] if len(recent) >= 2 else latest

        # FABIAN BREAKOUT: Must occur from balance edge and break VAH/VAL/LVN
        has_breakout = False
        breakout_price = None
        confidence = 0.0
        broken_level = None  # Initialize at function level

        if direction == "long":
            # Long breakout: Must break above VAH or LVN from balance
            breakout_levels = [val_high] + [lvn for lvn in lvns if lvn > val_high]

            # Check if previous candle was in balance (INSIDE Value Area) and current breaks out
            prev_in_balance = (
                val_low <= prev_candle["close"] <= val_high
            )  # Inside VA = balanced

            # Check for range expansion (structure alternative to volume)
            range_expansion = (latest["high"] - latest["low"]) > recent["high"].sub(
                recent["low"]
            ).mean() * self.breakout_size_multiplier

            # Volume expansion (delta proxy)
            volume_expansion = (
                latest["volume"]
                > recent["volume"].iloc[:-1].mean() * self.volume_expansion_multiplier
            )

            # Initiative = volume expansion OR range expansion (Fabian-correct)
            initiative = volume_expansion or range_expansion

            # Check minimum balance duration (avoid micro ranges)
            # TODO: Implement proper balance duration tracking in volume_profile.py
            # For now, assume sufficient balance (will be enhanced later)
            balance_duration = profile.get(
                "balance_candles", 50
            )  # Default to sufficient
            sufficient_balance = (
                balance_duration >= 10
            )  # At least 10 candles in balance

            current_breaks_higher = False
            for level in breakout_levels:
                # FIX: Use close (acceptance) not high (exploration wick)
                # Add buffer to prevent noise sensitivity
                buffer = level * self.out_of_balance_buffer

                if prev_candle["close"] <= level and latest["close"] > level + buffer:
                    current_breaks_higher = True
                    broken_level = level
                    break

            if (
                prev_in_balance
                and current_breaks_higher
                and initiative
                and sufficient_balance
            ):
                has_breakout = True
                breakout_price = latest["close"]

                # Dynamic confidence based on confirmation factors
                confidence = 0.6  # Base confidence
                if volume_expansion:
                    confidence += 0.2  # Strong volume confirmation
                if range_expansion:
                    confidence += 0.2  # Strong structure confirmation
                confidence = min(confidence, 1.0)

                self.logger.debug(
                    f"Fabian long breakout: broke {broken_level:.4f} from balance "
                    f"(volume_expansion={volume_expansion}, range_expansion={range_expansion}, "
                    f"balance_duration={balance_duration}, confidence={confidence:.1f})"
                )

        elif direction == "short":
            # Short breakout: Must break below VAL or LVN from balance
            breakout_levels = [val_low] + [lvn for lvn in lvns if lvn < val_low]

            # Check if previous candle was in balance (INSIDE Value Area) and current breaks out
            prev_in_balance = (
                val_low <= prev_candle["close"] <= val_high
            )  # Inside VA = balanced

            # Check for range expansion (structure alternative to volume)
            range_expansion = (latest["high"] - latest["low"]) > recent["high"].sub(
                recent["low"]
            ).mean() * self.breakout_size_multiplier

            # Volume expansion (delta proxy)
            volume_expansion = (
                latest["volume"]
                > recent["volume"].iloc[:-1].mean() * self.volume_expansion_multiplier
            )

            # Initiative = volume expansion OR range expansion (Fabian-correct)
            initiative = volume_expansion or range_expansion

            # Check minimum balance duration (avoid micro ranges)
            # TODO: Implement proper balance duration tracking in volume_profile.py
            # For now, assume sufficient balance (will be enhanced later)
            balance_duration = profile.get(
                "balance_candles", 50
            )  # Default to sufficient
            sufficient_balance = (
                balance_duration >= 10
            )  # At least 10 candles in balance

            current_breaks_lower = False
            for level in breakout_levels:
                # FIX: Use close (acceptance) not low (exploration wick)
                # Add buffer to prevent noise sensitivity
                buffer = level * self.out_of_balance_buffer

                if prev_candle["close"] >= level and latest["close"] < level - buffer:
                    current_breaks_lower = True
                    broken_level = level
                    break

            if (
                prev_in_balance
                and current_breaks_lower
                and initiative
                and sufficient_balance
            ):
                has_breakout = True
                breakout_price = latest["close"]

                # Dynamic confidence based on confirmation factors
                confidence = 0.6  # Base confidence
                if volume_expansion:
                    confidence += 0.2  # Strong volume confirmation
                if range_expansion:
                    confidence += 0.2  # Strong structure confirmation
                confidence = min(confidence, 1.0)

                self.logger.debug(
                    f"Fabian short breakout: broke {broken_level:.4f} from balance "
                    f"(volume_expansion={volume_expansion}, range_expansion={range_expansion}, "
                    f"balance_duration={balance_duration}, confidence={confidence:.1f})"
                )

        return {
            "has_breakout": has_breakout,
            "breakout_price": breakout_price,
            "confidence": confidence,
            "broken_level": broken_level,  # Which specific level was broken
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
        Generate trading signal using Fabian scalping approach.

        Current implementation: Entry after breakout + aggression + micro-conditions (candle approximations).
        True Fabian: Waits for tick-level micro-conditions (absorption, stalled delta, failed continuation).

        Args:
            symbol: Trading symbol
            df_5m: 5-minute candles for breakout analysis
            df_1m: 1-minute candles for aggression detection and micro-conditions
            df_profile: Optional profile timeframe candles
            timestamp: Optional datetime for backtesting

        Returns:
            Signal dict or None
        """
        if not self.enabled:
            return None

        # Check session
        if not self._is_valid_session(timestamp):
            self.logger.debug(f"[{symbol}] Outside trading session")
            return None

        # Step 1: Analyze market state (Fabian filter)
        market_state = self.analyze_market_state(df_5m, df_1m, df_profile)

        if not market_state["is_imbalanced"]:
            # Use profile dataframe if available, otherwise use 5m data
            price_df = df_profile if df_profile is not None else df_5m
            current_price = price_df.iloc[-1]["close"]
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
                f"Waiting for OUT OF BALANCE condition."
            )
            return None

        direction = market_state["direction"]
        if not direction:
            self.logger.info(f"[{symbol}] ❌ No clear direction detected")
            return None

        self.logger.info(
            f"[{symbol}] ✅ Market IMBALANCED - Direction: {direction.upper()}"
        )

        # 🎯 Fabian Scalping: Wait for breakout from balance, then enter on pullback

        # Step 2: Detect breakout from balance edge
        breakout = self.detect_breakout(df_5m, direction, market_state["profile"])

        if not breakout["has_breakout"]:
            self.logger.debug(
                f"[{symbol}] ❌ No breakout from balance detected. Waiting for structural breakout."
            )
            return None

        self.logger.info(
            f"[{symbol}] 🚀 BREAKOUT DETECTED: {direction.upper()} breakout @ {breakout['breakout_price']:.4f}"
        )

        # Step 3: Confirm with order-flow aggression (Fabian requirement)
        session = self._get_current_session(timestamp)
        aggression = self.order_flow.detect_aggression(
            df_1m, session=session, lookback=10
        )

        # Check for order-flow confirmation in the expected direction
        has_order_flow = False
        if direction == "long" and aggression.get("buy_aggression", False):
            has_order_flow = True
        elif direction == "short" and aggression.get("sell_aggression", False):
            has_order_flow = True

        if not has_order_flow:
            self.logger.debug(
                f"[{symbol}] ❌ No order-flow confirmation detected. Waiting for aggression."
            )
            return None

        self.logger.info(
            f"[{symbol}] 💥 ORDER-FLOW CONFIRMED: {direction.upper()} aggression detected"
        )

        # Step 4: Check for failure conditions (Fabian acceptance vs failure)
        profile = market_state["profile"]
        current_price = (
            df_profile.iloc[-1]["close"]
            if df_profile is not None
            else df_5m.iloc[-1]["close"]
        )
        val_high = profile.get("value_area_high", current_price)
        val_low = profile.get("value_area_low", current_price)

        # Failure condition 1: Price closed back inside value area
        latest_close = df_5m.iloc[-1]["close"]
        if val_low <= latest_close <= val_high:
            self.logger.debug(
                f"[{symbol}] ❌ FAILURE: Price closed back inside value area ({latest_close:.4f} within [{val_low:.4f}, {val_high:.4f}])"
            )
            return None

        # Failure condition 2: Order flow flipped against direction
        # Check if recent aggression is now against our direction
        recent_aggression = self.order_flow.detect_aggression(
            df_1m, session=session, lookback=3
        )
        order_flow_flipped = False

        if direction == "long" and recent_aggression.get("sell_aggression", False):
            # Long setup but recent selling pressure
            order_flow_flipped = True
        elif direction == "short" and recent_aggression.get("buy_aggression", False):
            # Short setup but recent buying pressure
            order_flow_flipped = True

        if order_flow_flipped:
            self.logger.debug(
                f"[{symbol}] ❌ FAILURE: Order flow flipped against {direction} direction"
            )
            return None

        self.logger.info(f"[{symbol}] ✅ SETUP VALID: No failure conditions detected")

        # Find entry location using volume profile (pullback to broken level)
        location = self.find_entry_location(
            df_5m,
            direction,
            market_state["profile"],
            df_profile,
            broken_level=breakout.get("broken_level"),  # Pass the actual broken level
        )

        # Step 5: Check for Fabian micro-entry conditions (absorption, micro pullback, failed continuation)
        # This is a simplified approximation since we don't have tick/order book data
        if self.require_micro_conditions:
            if not self._check_entry_micro_conditions(
                df_5m, df_1m, location["entry_price"], direction
            ):
                self.logger.debug(
                    f"[{symbol}] ❌ MICRO CONDITIONS NOT MET: No absorption, pullback, or failed continuation at entry level"
                )
                return None

            self.logger.info(
                f"[{symbol}] ✅ MICRO CONDITIONS MET: Entry conditions satisfied"
            )
        else:
            self.logger.debug(
                f"[{symbol}] ⏭️ MICRO CONDITIONS SKIPPED: Config disabled micro-condition checking"
            )

        if not location["entry_price"]:
            self.logger.debug(
                f"[{symbol}] ❌ No valid entry location found (no LVNs or value area)"
            )
            return None

        # Create signal data for limit order placement
        signal_data = {
            "symbol": symbol,
            "side": direction,  # Use "side" to match _execute_signal expectations
            "entry_price": location["entry_price"],
            "stop_loss": location["stop_loss"],
            "take_profit": location["take_profit"],
            "confidence": market_state["confidence"],
            "reason": f"Fabian filter passed - {direction.upper()} signal",
            "market_state": market_state,
            "location": location,
            "session": self._get_current_session(timestamp),
            "signal_type": "fabian_market",
            "timestamp": datetime.now(),
        }

        self.logger.info(
            f"[{symbol}] 🎯 Fabian Signal Generated: {direction.upper()} @ {location['entry_price']:.4f} "
            f"(SL: {location['stop_loss']:.4f}, TP: {location['take_profit']:.4f})"
        )

        return signal_data

    def _check_entry_micro_conditions(
        self,
        df_5m: pd.DataFrame,
        df_1m: pd.DataFrame,
        entry_price: float,
        direction: str,
    ) -> bool:
        """
        Check for Fabian micro-entry conditions using candle patterns.

        Since we don't have tick/order book data, we approximate:
        - Absorption: Candle opens near entry level, closes opposite direction
        - Micro pullback: Small candle that tests entry level
        - Failed continuation: Candle tries to continue breakout but reverses

        Args:
            df_5m: 5-minute candles for analysis
            df_1m: 1-minute candles for precise timing
            entry_price: The calculated entry price
            direction: 'long' or 'short'

        Returns:
            True if micro-conditions are met, False otherwise
        """
        if len(df_1m) < 5:
            return True  # Not enough data, allow entry

        # Use 1-minute candles for micro-analysis (last 5 candles)
        recent_1m = df_1m.tail(5)
        latest_1m = recent_1m.iloc[-1]

        # Define entry zone (small range around entry price)
        entry_zone_buffer = entry_price * self.entry_zone_buffer_pct
        entry_zone_low = entry_price - entry_zone_buffer
        entry_zone_high = entry_price + entry_zone_buffer

        # Check 1: ABSORPTION - Candle opens in entry zone, closes opposite to breakout direction
        if direction == "long":
            # For long entry: Absorption candle opens near entry, closes DOWN (selling absorbed)
            absorption = (
                entry_zone_low <= latest_1m["open"] <= entry_zone_high
                and latest_1m["close"] < latest_1m["open"]  # Closes lower
                and latest_1m["volume"]
                > recent_1m["volume"].iloc[:-1].mean() * 1.2  # Higher volume
            )
        else:  # short
            # For short entry: Absorption candle opens near entry, closes UP (buying absorbed)
            absorption = (
                entry_zone_low <= latest_1m["open"] <= entry_zone_high
                and latest_1m["close"] > latest_1m["open"]  # Closes higher
                and latest_1m["volume"]
                > recent_1m["volume"].iloc[:-1].mean() * 1.2  # Higher volume
            )

        if absorption:
            self.logger.debug(
                f"[{direction.upper()}] Absorption detected at entry level"
            )
            return True

        # Check 2: MICRO PULLBACK - Small candle that tests entry level
        candle_range = abs(latest_1m["high"] - latest_1m["low"])
        avg_range = recent_1m["high"].iloc[:-1] - recent_1m["low"].iloc[:-1]
        avg_range = abs(avg_range).mean()

        is_small_candle = candle_range < avg_range * self.small_candle_threshold
        tests_entry_level = (
            (
                latest_1m["low"] <= entry_price <= latest_1m["high"]
            )  # Price touched entry
            or abs(latest_1m["close"] - entry_price) / entry_price
            < 0.002  # Within 0.2% of entry
        )

        if is_small_candle and tests_entry_level:
            self.logger.debug(
                f"[{direction.upper()}] Micro pullback detected at entry level"
            )
            return True

        # Check 3: FAILED CONTINUATION - Candle tries to continue breakout but fails
        prev_candle = recent_1m.iloc[-2]

        if direction == "long":
            # Failed long continuation: Previous candle was bullish, current reverses down
            failed_continuation = (
                prev_candle["close"] > prev_candle["open"]  # Previous was bullish
                and latest_1m["close"]
                < prev_candle["close"]  # Current closes below previous
                and latest_1m["close"] < latest_1m["open"]  # Current is bearish
            )
        else:  # short
            # Failed short continuation: Previous candle was bearish, current reverses up
            failed_continuation = (
                prev_candle["close"] < prev_candle["open"]  # Previous was bearish
                and latest_1m["close"]
                > prev_candle["close"]  # Current closes above previous
                and latest_1m["close"] > latest_1m["open"]  # Current is bullish
            )

        if failed_continuation:
            self.logger.debug(
                f"[{direction.upper()}] Failed continuation (trap) detected at entry level"
            )
            return True

        # Check 4: SIMPLE ENTRY ZONE TOUCH - At minimum, price must have touched entry zone recently
        # This is the most basic condition - ensures we're not entering randomly
        touched_entry_zone = False
        for _, candle in recent_1m.iterrows():
            if candle["low"] <= entry_price <= candle["high"]:
                touched_entry_zone = True
                break

        if not touched_entry_zone:
            self.logger.debug(
                f"[{direction.upper()}] Price has not touched entry zone recently"
            )
            return False

        # If we get here, basic touch condition is met but no strong micro-condition
        # Allow entry but log that it's not ideal
        self.logger.debug(
            f"[{direction.upper()}] Basic entry zone touch only - no strong micro-condition"
        )
        return True  # Allow entry as fallback

    def set_data_fetcher(self, callback):
        """
        Stub method for compatibility with main bot initialization.
        Fabian scalping doesn't use async monitoring.
        """
        # Store for compatibility but don't use
        self.data_fetcher_callback = callback

    async def check_monitored_symbols_async(self):
        """
        Stub method for compatibility with main bot.
        Fabian scalping generates signals directly, no async monitoring.
        """
        # Fabian strategy doesn't monitor symbols asynchronously
        return []

    async def run_async_monitoring(self):
        """
        Stub method for compatibility with main bot.
        Fabian scalping doesn't run background monitoring tasks.
        """
        # Fabian strategy doesn't need background monitoring
        # It generates signals directly in the main loop
        pass

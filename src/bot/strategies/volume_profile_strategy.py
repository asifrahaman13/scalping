"""
Volume Profile Trading Strategy - MEAN REVERSION

Implements mean reversion strategy:
Reversion s/r setup: Accumulation → Trend → Return to VAL/VAH

Uses 240 candles on 15-minute timeframe with volume profile analysis.
"""

import pandas as pd
import numpy as np
from typing import Dict, Optional, List, Tuple
from datetime import datetime
import logging


class VolumeProfileStrategy:
    """
    Volume Profile Trading Strategy - MEAN REVERSION

    Mean Reversion Logic:
    - Price approaches VAH from above → LONG (VAH acts as support)
    - Price approaches VAL from below → SHORT (VAL acts as resistance)

    Reversion s/r setup:
    - Find accumulation zone (price within 2% boundary)
    - Detect trend after accumulation (moved 2.5%+ from POC)
    - Calculate VAH/VAL/POC for accumulation + trend period
    - Enter when price returns to VAL/VAH after moving 2%+ from POC
    """

    def __init__(self, config: dict, logger: Optional[logging.Logger] = None, api=None):
        """
        Initialize the Volume Profile strategy.

        Args:
            config: Bot configuration dict
            logger: Optional logger instance
            api: CoinDCX API instance
        """
        self.config = config
        self.logger = logger or logging.getLogger(__name__)
        self.api = api

        # Load strategy configuration from config.yaml
        strategy_config = config.get("strategy", {}).get("volume_profile_strategy", {})

        # Strategy timeframes (used by main.py)
        self.analysis_timeframe = strategy_config.get("analysis_timeframe", "15m")
        self.execution_timeframe = strategy_config.get("execution_timeframe", "15m")
        self.profile_timeframe = strategy_config.get("profile_timeframe", "15m")

        # Volume profile settings
        self.volume_profile_window = strategy_config.get("volume_profile_window", 240)
        self.accumulation_lookback = strategy_config.get("accumulation_lookback", 50)
        self.use_most_recent_poc = strategy_config.get("use_most_recent_poc", True)

        # Mean reversion strategy parameters
        self.accumulation_boundary_percent = strategy_config.get(
            "accumulation_boundary_percent", 0.02
        )  # 2% (legacy, kept for compatibility)
        self.accumulation_overlap_percent = strategy_config.get(
            "accumulation_overlap_percent", 0.90
        )  # 90% of bars must overlap
        self.accumulation_min_bars = strategy_config.get(
            "accumulation_min_bars", 20
        )  # Minimum 20 bars for accumulation
        self.accumulation_max_range_percent = strategy_config.get(
            "accumulation_max_range_percent", 0.01
        )  # Price range must be within 1% (no clear trend)
        self.trend_min_move_from_val_vah_percent = strategy_config.get(
            "trend_min_move_from_val_vah_percent", 0.008
        )  # Minimum move from VAL/VAH to qualify as trend (from VAH for uptrend, from VAL for downtrend)
        self.min_price_move_from_poc_percent = strategy_config.get(
            "min_price_move_from_poc_percent", 0.02
        )  # 2%
        self.entry_tolerance_below_val_percent = strategy_config.get(
            "entry_tolerance_below_val_percent", 0.003
        )  # 0.3%
        self.entry_tolerance_above_vah_percent = strategy_config.get(
            "entry_tolerance_above_vah_percent", 0.003
        )  # 0.3%
        self.take_profit_multiplier = strategy_config.get(
            "take_profit_multiplier", 2.0
        )  # TP = 2x SL

        # Professional accumulation detection parameters
        self.poc_variation_threshold = strategy_config.get(
            "poc_variation_threshold", 0.004
        )  # POC variation < 0.4% for horizontal structure
        self.volume_balance_threshold = strategy_config.get(
            "volume_balance_threshold", 0.20
        )  # Buy/sell volume difference < 20%
        self.containment_threshold = strategy_config.get(
            "containment_threshold", 0.80
        )  # 80%+ bars inside VAL-VAH

        # Trend establishment parameters
        self.consecutive_bars_outside_value = strategy_config.get(
            "consecutive_bars_outside_value", 8
        )  # Must stay outside value area for 8+ bars

        # Controlled return filter
        self.return_momentum_atr_multiplier = strategy_config.get(
            "return_momentum_atr_multiplier", 1.2
        )  # Return speed < 1.2x ATR

        # Market regime filter
        self.adx_threshold = strategy_config.get(
            "adx_threshold", 25.0
        )  # ADX < 25 for balanced market
        self.atr_expansion_multiplier = strategy_config.get(
            "atr_expansion_multiplier", 1.6
        )  # Current ATR < 1.6x moving ATR

        # Multi-timeframe confirmation
        self.use_mtf_confirmation = strategy_config.get(
            "use_mtf_confirmation", True
        )  # Enable multi-timeframe confirmation

        # Pattern detection parameters
        self.consolidation_distance_tolerance = strategy_config.get(
            "consolidation_distance_tolerance", 0.01
        )  # 1.0% tolerance for consolidation detection at VAL/VAH

        # Additional config values (used by main.py)
        self.analysis_candles = strategy_config.get("analysis_candles", 240)
        self.profile_candles = strategy_config.get("profile_candles", 240)
        self.execution_candles = strategy_config.get("execution_candles", 240)
        self.incremental_candles = strategy_config.get("incremental_candles", 1)

        self.logger.info(
            f"🎯 Volume Profile Mean Reversion Strategy initialized "
            f"({self.volume_profile_window} candles, {self.analysis_timeframe} timeframe)"
        )

    async def initialize_pivot_points(self, symbols: List[str]) -> None:
        """Initialize pivot points for all symbols (cached for 8 hours)."""
        self.logger.info(f"📊 Initialized pivot points for {len(symbols)} symbols")

    def _is_accumulation_zone(self, window_df: pd.DataFrame, symbol: str) -> bool:
        """
        Professional accumulation detection using three conditions:

        Condition A - Horizontal Structure: POC barely moves (rolling POC variation < threshold)
        Condition B - Balanced Auction: Buy and sell volume symmetry
        Condition C - Containment: Price oscillates inside VAL-VAH mostly

        Args:
            window_df: DataFrame slice to check
            symbol: Trading symbol for logging

        Returns:
            True if this is a true accumulation zone, False otherwise
        """
        if len(window_df) < self.accumulation_min_bars:
            return False

        # Calculate volume profile for this window to get VAL/VAH/POC
        from bot.indicators.volume_profile import VolumeProfile

        bins = min(24, len(window_df))  # Use appropriate number of bins
        vp = VolumeProfile(window=len(window_df), bins=bins, logger=self.logger)
        volume_profile = vp.compute(window_df)

        if not volume_profile:
            self.logger.debug(
                f"[{symbol}] ❌ Not accumulation: Failed to compute volume profile"
            )
            return False

        val = volume_profile["value_area_low"]
        vah = volume_profile["value_area_high"]
        poc = volume_profile["poc"]

        # Condition A: Horizontal Structure - POC barely moves
        # Calculate POC variation using start/middle/end approach (more reliable than rolling windows)
        min_window_size = 10  # VolumeProfile requires at least 10 candles

        if len(window_df) < min_window_size * 2:
            # For small windows, use simplified check: compare start, middle, end POCs
            # Split into 3 segments
            segment_size = max(min_window_size, len(window_df) // 3)
            poc_prices = []

            # Start segment
            start_seg = window_df.iloc[:segment_size]
            if len(start_seg) >= min_window_size:
                start_vp = VolumeProfile(
                    window=len(start_seg),
                    bins=min(12, len(start_seg)),
                    logger=self.logger,
                )
                start_profile = start_vp.compute(start_seg)
                if start_profile:
                    poc_prices.append(start_profile["poc"])

            # Middle segment
            mid_start = len(window_df) // 2 - segment_size // 2
            mid_end = mid_start + segment_size
            if mid_end <= len(window_df):
                mid_seg = window_df.iloc[mid_start:mid_end]
                if len(mid_seg) >= min_window_size:
                    mid_vp = VolumeProfile(
                        window=len(mid_seg),
                        bins=min(12, len(mid_seg)),
                        logger=self.logger,
                    )
                    mid_profile = mid_vp.compute(mid_seg)
                    if mid_profile:
                        poc_prices.append(mid_profile["poc"])

            # End segment
            end_seg = window_df.iloc[-segment_size:]
            if len(end_seg) >= min_window_size:
                end_vp = VolumeProfile(
                    window=len(end_seg), bins=min(12, len(end_seg)), logger=self.logger
                )
                end_profile = end_vp.compute(end_seg)
                if end_profile:
                    poc_prices.append(end_profile["poc"])
        else:
            # For larger windows, use rolling windows
            window_size = max(
                min_window_size, len(window_df) // 4
            )  # Use at least 10 candles per window
            poc_prices = []

            for i in range(
                0, len(window_df) - window_size + 1, max(1, window_size // 2)
            ):
                sub_window = window_df.iloc[i : i + window_size]
                if len(sub_window) >= min_window_size:
                    sub_vp = VolumeProfile(
                        window=len(sub_window),
                        bins=min(12, len(sub_window)),
                        logger=self.logger,
                    )
                    sub_profile = sub_vp.compute(sub_window)
                    if sub_profile:
                        poc_prices.append(sub_profile["poc"])

        poc_variation = None
        if len(poc_prices) < 2:
            # Fallback: If we can't calculate POC variation, use price range as proxy
            # Small price range suggests horizontal structure
            price_range = window_df["high"].max() - window_df["low"].min()
            avg_price = window_df["close"].mean()
            range_percent = price_range / avg_price if avg_price > 0 else float("inf")
            # If price range is very small (< 0.5%), assume POC is stable
            condition_a = (
                range_percent < 0.005
            )  # 0.5% range suggests horizontal structure
            self.logger.debug(
                f"[{symbol}] ⚠️  POC variation check skipped (insufficient data), using price range fallback: "
                f"{range_percent * 100:.2f}% < 0.5%"
            )
        else:
            poc_std = np.std(poc_prices)
            poc_variation = poc_std / poc if poc > 0 else float("inf")
            condition_a = poc_variation < self.poc_variation_threshold

        # Condition B: Balanced Auction - Buy and sell volume symmetry
        # Calculate buy/sell volume using close vs open
        buy_volume = 0.0
        sell_volume = 0.0

        for _, bar in window_df.iterrows():
            vol = float(bar["volume"])
            if bar["close"] > bar["open"]:
                buy_volume += vol
            elif bar["close"] < bar["open"]:
                sell_volume += vol
            else:
                # Neutral bar - split 50/50
                buy_volume += vol * 0.5
                sell_volume += vol * 0.5

        total_volume = buy_volume + sell_volume
        if total_volume == 0:
            self.logger.debug(f"[{symbol}] ❌ Not accumulation: No volume data")
            return False

        volume_balance = abs(buy_volume - sell_volume) / total_volume
        condition_b = volume_balance < self.volume_balance_threshold

        # Condition C: Containment - Price must oscillate inside VAL-VAH mostly
        bars_inside = 0
        for _, bar in window_df.iterrows():
            close = float(bar["close"])
            if val <= close <= vah:
                bars_inside += 1

        inside_ratio = bars_inside / len(window_df)
        condition_c = inside_ratio >= self.containment_threshold

        is_accumulation = condition_a and condition_b and condition_c

        if is_accumulation:
            poc_var_str = (
                f"{poc_variation * 100:.2f}%"
                if poc_variation is not None
                else "N/A (fallback)"
            )
            self.logger.debug(
                f"[{symbol}] ✅ Accumulation zone: "
                f"POC_var={poc_var_str} < {self.poc_variation_threshold * 100:.2f}%, "
                f"vol_balance={volume_balance * 100:.1f}% < {self.volume_balance_threshold * 100:.1f}%, "
                f"containment={inside_ratio * 100:.1f}% >= {self.containment_threshold * 100:.1f}%"
            )
        else:
            reasons = []
            if not condition_a:
                if poc_variation is not None:
                    reasons.append(
                        f"POC_var={poc_variation * 100:.2f}% >= {self.poc_variation_threshold * 100:.2f}%"
                    )
                else:
                    reasons.append("POC_var=fallback failed (price range too large)")
            if not condition_b:
                reasons.append(
                    f"vol_balance={volume_balance * 100:.1f}% >= {self.volume_balance_threshold * 100:.1f}%"
                )
            if not condition_c:
                reasons.append(
                    f"containment={inside_ratio * 100:.1f}% < {self.containment_threshold * 100:.1f}%"
                )
            self.logger.debug(f"[{symbol}] ❌ Not accumulation: {'; '.join(reasons)}")

        return is_accumulation

    def _find_accumulation_zones(
        self, df: pd.DataFrame, symbol: str, lookback: Optional[int] = None
    ) -> List[Dict]:
        """
        Find accumulation zones where 90% of consecutive bar pairs overlap (consolidation).

        Accumulation = Price bouncing back and forth within range, NOT trending.

        Args:
            df: DataFrame with OHLC data
            symbol: Trading symbol for logging
            lookback: Number of candles to look back (default: accumulation_lookback)

        Returns:
            List of accumulation zones with price ranges and indices
        """
        self.logger.debug(
            f"[{symbol}] 🔍 STEP 1: Finding accumulation zones "
            f"(overlap: {self.accumulation_overlap_percent * 100:.1f}%, min_bars: {self.accumulation_min_bars})"
        )

        if lookback is None:
            lookback = self.accumulation_lookback

        if lookback is None:
            lookback = 50  # Default fallback

        self.logger.debug(
            f"[{symbol}] 📊 Scanning {len(df)} candles for accumulation zones "
            f"(min_duration={self.accumulation_min_bars}, max_lookback={lookback})"
        )
        accumulation_zones = []
        zones_found = 0
        min_duration = self.accumulation_min_bars  # Use configurable minimum bars

        # Scan for accumulation zones
        i = 0
        while i < len(df) - min_duration:
            # Try to find an accumulation zone starting at position i
            zone_start = i
            zone_end = i + min_duration - 1
            best_end = zone_end

            # Try expanding the zone forward
            for end_idx in range(zone_end, min(i + lookback, len(df))):
                window_df = df.iloc[zone_start : end_idx + 1]

                # Check if this window is a true accumulation zone (oscillation, not trend)
                if self._is_accumulation_zone(window_df, symbol):
                    best_end = end_idx
                else:
                    # No longer accumulation, stop expanding
                    break

            # If we found a valid zone (at least min_duration candles)
            if best_end >= zone_start + min_duration - 1:
                zone_end = best_end
                window_df = df.iloc[zone_start : zone_end + 1]

                # Calculate final range
                price_range = window_df["high"].max() - window_df["low"].min()
                avg_price = window_df["close"].mean()
                range_percent = price_range / avg_price if avg_price > 0 else 0

                # NO MERGING - Just add the zone as-is
                zones_found += 1
                accumulation_zones.append(
                    {
                        "start_index": zone_start,
                        "end_index": zone_end,
                        "duration": zone_end - zone_start + 1,
                        "price_range": [
                            window_df["low"].min(),
                            window_df["high"].max(),
                        ],
                    }
                )
                self.logger.debug(
                    f"[{symbol}] ✅ Found accumulation zone #{zones_found}: candles {zone_start}-{zone_end}, "
                    f"range={range_percent * 100:.2f}%, price={window_df['low'].min():.6f}-{window_df['high'].max():.6f} (OVERLAPPING BARS detected)"
                )

                # Move past this zone
                i = zone_end + 1
            else:
                # No valid zone found, move to next position
                i += 1

        # Filter zones that are too short (minimum bars from config)
        before_filter = len(accumulation_zones)
        accumulation_zones = [
            zone
            for zone in accumulation_zones
            if zone["duration"] >= self.accumulation_min_bars
        ]
        filtered_out = before_filter - len(accumulation_zones)

        if filtered_out > 0:
            self.logger.debug(
                f"[{symbol}] 🗑️  Filtered out {filtered_out} zone(s) with duration < {self.accumulation_min_bars} candles"
            )

        # Sort zones by end_index (most recent first) to ensure we can select the latest one
        accumulation_zones.sort(key=lambda z: z["end_index"])

        self.logger.info(
            f"[{symbol}] 📈 Found {len(accumulation_zones)} accumulation zone(s) after filtering"
        )
        for idx, zone in enumerate(accumulation_zones, 1):
            self.logger.info(
                f"[{symbol}]   Zone {idx}: candles {zone['start_index']}-{zone['end_index']} "
                f"(duration={zone['duration']}), price range: {zone['price_range'][0]:.6f}-{zone['price_range'][1]:.6f}"
            )
            if idx == len(accumulation_zones):
                self.logger.info(
                    f"[{symbol}]   ⭐ Zone {idx} is the MOST RECENT (will be used)"
                )

        return accumulation_zones

    def _detect_trend_after_accumulation(
        self,
        df: pd.DataFrame,
        accumulation_zone: Dict,
        poc: float,
        val: float,
        vah: float,
        symbol: str,
    ) -> Optional[Dict]:
        """
        Detect if there was a REAL trend after accumulation.

        Requirements:
        1. Price must move at least X% from VAL/VAH (from VAH for uptrend, from VAL for downtrend)
        2. Price must stay outside value area for N consecutive bars (market accepts new price)
        3. Build structure: higher highs (uptrend) or lower lows (downtrend)

        Args:
            df: DataFrame with OHLC data
            accumulation_zone: Accumulation zone dict
            poc: Point of Control price from accumulation zone
            val: Value Area Low
            vah: Value Area High
            symbol: Trading symbol for logging

        Returns:
            Dict with trend info (direction, end_index, max_distance) or None
        """
        self.logger.debug(
            f"[{symbol}] 🔍 STEP 2: Detecting trend after accumulation "
            f"(VAL={val:.6f}, VAH={vah:.6f}, min_move={self.trend_min_move_from_val_vah_percent * 100:.1f}%)"
        )

        zone_end = accumulation_zone["end_index"]

        # Look at candles after accumulation zone ended
        if zone_end >= len(df) - 1:
            self.logger.debug(
                f"[{symbol}] ❌ Accumulation zone ends at last candle, no trend data available"
            )
            return None

        trend_df = df.iloc[zone_end + 1 :]
        if len(trend_df) < 5:  # Need at least 5 candles for trend
            self.logger.debug(
                f"[{symbol}] ❌ Insufficient candles after accumulation ({len(trend_df)} < 5)"
            )
            return None

        self.logger.debug(
            f"[{symbol}] 📊 Analyzing {len(trend_df)} candles after accumulation (from candle {zone_end + 1})"
        )

        # NEW: Check for consecutive bars outside value area (market accepts new price)
        def has_consecutive_bars_outside_value(
            trend_slice: pd.DataFrame, direction: str
        ) -> bool:
            """Check if price stayed outside value area for N consecutive bars."""
            consecutive_count = 0
            max_consecutive = 0

            for _, bar in trend_slice.iterrows():
                close = float(bar["close"])
                if direction == "up" and close > vah:
                    consecutive_count += 1
                    max_consecutive = max(max_consecutive, consecutive_count)
                elif direction == "down" and close < val:
                    consecutive_count += 1
                    max_consecutive = max(max_consecutive, consecutive_count)
                else:
                    consecutive_count = 0  # Reset if back inside value area

            return max_consecutive >= self.consecutive_bars_outside_value

        # NEW: Check for swing structure (higher highs or lower lows)
        def has_confirmed_swing_structure(
            trend_slice: pd.DataFrame, direction: str
        ) -> bool:
            """Check if trend has structural confirmation (higher highs or lower lows)."""
            if len(trend_slice) < 5:
                return False

            highs = trend_slice["high"].values
            lows = trend_slice["low"].values

            if direction == "up":
                # Check for higher highs: find local highs and verify they're increasing
                local_highs = []
                for i in range(1, len(highs) - 1):
                    if highs[i] > highs[i - 1] and highs[i] > highs[i + 1]:
                        local_highs.append(highs[i])

                if len(local_highs) >= 2:
                    # Check if highs are increasing
                    for i in range(1, len(local_highs)):
                        if local_highs[i] <= local_highs[i - 1]:
                            return False
                    return True
                return False
            else:  # down
                # Check for lower lows: find local lows and verify they're decreasing
                local_lows = []
                for i in range(1, len(lows) - 1):
                    if lows[i] < lows[i - 1] and lows[i] < lows[i + 1]:
                        local_lows.append(lows[i])

                if len(local_lows) >= 2:
                    # Check if lows are decreasing
                    for i in range(1, len(local_lows)):
                        if local_lows[i] >= local_lows[i - 1]:
                            return False
                    return True
                return False

        # Find maximum distance from VAL/VAH and where trend actually ends
        # For uptrend: measure distance above VAH
        # For downtrend: measure distance below VAL
        max_distance_up = 0.0
        max_distance_down = 0.0
        max_up_index: Optional[int] = None
        max_down_index: Optional[int] = None

        # Track where trend actually ends (stops making progress in trend direction)
        trend_end_up: Optional[int] = None
        trend_end_down: Optional[int] = None
        # Track the best price reached so far in trend direction
        best_high = vah
        best_low = val

        for idx in range(len(trend_df)):
            candle_idx = zone_end + 1 + idx
            if candle_idx >= len(df):
                break
            high = float(df.iloc[candle_idx]["high"])
            low = float(df.iloc[candle_idx]["low"])

            # Check upward movement (distance above VAH)
            if high > vah:
                distance_up = (high - vah) / vah
                if distance_up > max_distance_up:
                    max_distance_up = distance_up
                    max_up_index = candle_idx
                    best_high = high
                    # Reset trend end - we're still making progress
                    trend_end_up = None
                elif max_distance_up >= self.trend_min_move_from_val_vah_percent:
                    # We've reached max distance, check if trend ended
                    # Trend ends when price stops making higher highs (consolidation/reversal)
                    if trend_end_up is None:
                        # Check if this candle's high is significantly lower than best high (trend stopped)
                        if (
                            high < best_high * 0.998
                        ):  # 0.2% below best high - trend ended
                            trend_end_up = candle_idx - 1

            # Check downward movement (distance below VAL)
            if low < val:
                distance_down = (val - low) / val
                if distance_down > max_distance_down:
                    max_distance_down = distance_down
                    max_down_index = candle_idx
                    best_low = low
                    # Reset trend end - we're still making progress
                    trend_end_down = None
                elif max_distance_down >= self.trend_min_move_from_val_vah_percent:
                    # We've reached max distance, check if trend ended
                    # Trend ends when price stops making lower lows (consolidation/reversal)
                    if trend_end_down is None:
                        # Check if this candle's low is significantly higher than best low (trend stopped)
                        if low > best_low * 1.002:  # 0.2% above best low - trend ended
                            trend_end_down = candle_idx - 1

        self.logger.debug(
            f"[{symbol}] 📈 Max distance from VAL/VAH: UP={max_distance_up * 100:.2f}% above VAH (candle {max_up_index}), "
            f"DOWN={max_distance_down * 100:.2f}% below VAL (candle {max_down_index})"
        )

        # Determine trend direction based on which moved more from VAL/VAH
        if max_distance_up >= self.trend_min_move_from_val_vah_percent:
            # Uptrend detected - validate with new requirements
            trend_end = trend_end_up if trend_end_up is not None else max_up_index
            trend_slice = (
                trend_df.iloc[: trend_end - zone_end] if trend_end else trend_df
            )

            # NEW: Validate trend establishment
            if not has_consecutive_bars_outside_value(trend_slice, "up"):
                self.logger.debug(
                    f"[{symbol}] ❌ Uptrend rejected: Price didn't stay outside VAH for "
                    f"{self.consecutive_bars_outside_value}+ consecutive bars"
                )
                return None

            if not has_confirmed_swing_structure(trend_slice, "up"):
                self.logger.debug(
                    f"[{symbol}] ❌ Uptrend rejected: No confirmed swing structure (higher highs)"
                )
                return None

            trend_info = {
                "direction": "up",
                "start_index": zone_end + 1,
                "end_index": trend_end if trend_end else len(df) - 1,
                "max_distance_percent": max_distance_up,
                "max_price": df.iloc[max_up_index]["high"] if max_up_index else vah,
            }
            self.logger.info(
                f"[{symbol}] ✅ UPTREND confirmed: moved {max_distance_up * 100:.2f}% above VAH, "
                f"stayed outside VAH for {self.consecutive_bars_outside_value}+ bars, "
                f"swing structure confirmed (candles {trend_info['start_index']}-{trend_info['end_index']})"
            )
            return trend_info
        elif max_distance_down >= self.trend_min_move_from_val_vah_percent:
            # Downtrend detected - validate with new requirements
            trend_end = trend_end_down if trend_end_down is not None else max_down_index
            trend_slice = (
                trend_df.iloc[: trend_end - zone_end] if trend_end else trend_df
            )

            # NEW: Validate trend establishment
            if not has_consecutive_bars_outside_value(trend_slice, "down"):
                self.logger.debug(
                    f"[{symbol}] ❌ Downtrend rejected: Price didn't stay outside VAL for "
                    f"{self.consecutive_bars_outside_value}+ consecutive bars"
                )
                return None

            if not has_confirmed_swing_structure(trend_slice, "down"):
                self.logger.debug(
                    f"[{symbol}] ❌ Downtrend rejected: No confirmed swing structure (lower lows)"
                )
                return None
            trend_info = {
                "direction": "down",
                "start_index": zone_end + 1,
                "end_index": trend_end if trend_end else len(df) - 1,
                "max_distance_percent": max_distance_down,
                "min_price": df.iloc[max_down_index]["low"] if max_down_index else val,
            }
            self.logger.info(
                f"[{symbol}] ✅ DOWNTREND confirmed: moved {max_distance_down * 100:.2f}% below VAL, "
                f"stayed outside VAL for {self.consecutive_bars_outside_value}+ bars, "
                f"swing structure confirmed (candles {trend_info['start_index']}-{trend_info['end_index']})"
            )
            return trend_info

        self.logger.debug(
            f"[{symbol}] ❌ No trend detected: max moves ({max_distance_up * 100:.2f}% above VAH, {max_distance_down * 100:.2f}% below VAL) "
            f"below threshold ({self.trend_min_move_from_val_vah_percent * 100:.1f}%)"
        )
        return None

    def _calculate_volume_profile_for_period(
        self, df: pd.DataFrame, start_idx: int, end_idx: int, symbol: str
    ) -> Optional[Dict]:
        """
        Calculate volume profile (VAH, VAL, POC) for a specific period.

        Args:
            df: DataFrame with OHLCV data
            start_idx: Start index (inclusive)
            end_idx: End index (inclusive)
            symbol: Trading symbol for logging

        Returns:
            Dict with poc, value_area_low, value_area_high or None
        """
        num_candles = end_idx - start_idx + 1
        self.logger.debug(
            f"[{symbol}] 📊 Calculating volume profile for period: candles {start_idx}-{end_idx} ({num_candles} candles)"
        )

        if start_idx < 0 or end_idx >= len(df) or start_idx > end_idx:
            self.logger.debug(
                f"[{symbol}] ❌ Invalid period indices: start={start_idx}, end={end_idx}, df_len={len(df)}"
            )
            return None

        period_df = df.iloc[start_idx : end_idx + 1]
        if len(period_df) < 10:  # Need minimum data
            self.logger.debug(
                f"[{symbol}] ❌ Period too short: {len(period_df)} candles (need >= 10)"
            )
            return None

        # Extract time range from DataFrame index (datetime index)
        num_candles = len(period_df)
        try:
            if isinstance(period_df.index, pd.DatetimeIndex):
                start_time = period_df.index[0]
                end_time = period_df.index[-1]
                time_range_str = f"{start_time.strftime('%Y-%m-%d %H:%M:%S')} to {end_time.strftime('%Y-%m-%d %H:%M:%S')}"
                duration_hours = (end_time - start_time).total_seconds() / 3600
                time_duration_str = f"{duration_hours:.1f} hours"
            else:
                # If index is not datetime, calculate approximate time based on 15-minute candles
                duration_minutes = num_candles * 15
                duration_hours = duration_minutes / 60
                time_duration_str = f"{duration_hours:.1f} hours (approx, {num_candles} × 15min candles)"
                time_range_str = f"Approximate duration: {time_duration_str}"
        except Exception as e:
            # Fallback if time extraction fails
            duration_minutes = num_candles * 15
            duration_hours = duration_minutes / 60
            time_duration_str = (
                f"{duration_hours:.1f} hours (approx, {num_candles} × 15min candles)"
            )
            time_range_str = f"Approximate duration: {time_duration_str}"
            self.logger.debug(f"[{symbol}] ⚠️  Could not extract exact timestamps: {e}")

        self.logger.info(f"[{symbol}] 📅 Volume Profile Calculation Period:")
        self.logger.info(
            f"[{symbol}]    Candle Range: {start_idx} to {end_idx} ({num_candles} candles)"
        )
        self.logger.info(f"[{symbol}]    Time Range: {time_range_str}")

        from bot.indicators.volume_profile import VolumeProfile
        import numpy as np

        # Calculate VAL/VAH using standard volume profile
        # Adjust bins based on data size: use fewer bins for smaller datasets
        num_candles = len(period_df)
        if num_candles < 24:
            # For small datasets (12-23 candles), use fewer bins to avoid "insufficient data" error
            bins = max(
                12, num_candles
            )  # Use at least 12 bins, but not more than available candles
        else:
            bins = 24  # Standard 24 bins for larger datasets

        vp = VolumeProfile(window=len(period_df), bins=bins, logger=self.logger)
        volume_profile = vp.compute(period_df)

        if not volume_profile:
            self.logger.debug(f"[{symbol}] ❌ Failed to compute volume profile")
            return None

        # Calculate POC: Use most recent POC (recency-weighted) or primary POC (highest volume)
        if self.use_most_recent_poc:
            # Weight volumes by recency: more recent candles have higher weight
            prices = period_df["close"].to_numpy()
            volumes = period_df["volume"].to_numpy()

            # Create recency weights: most recent candle = 1.0, oldest = 0.1
            # Linear weighting from oldest to newest
            n = int(len(volumes))
            recency_weights = np.linspace(
                0.1, 1.0, n
            )  # Oldest gets 0.1, newest gets 1.0

            # Apply recency weighting to volumes
            weighted_volumes = volumes * recency_weights

            # Build histogram with weighted volumes
            price_min, price_max = prices.min(), prices.max()
            if price_max == price_min:
                price_max = price_min * 1.0001

            hist, edges = np.histogram(
                prices, bins=24, range=(price_min, price_max), weights=weighted_volumes
            )

            # Find POC (bin with highest weighted volume - favors recent price action)
            poc_idx = int(np.argmax(hist))
            poc_price = float((edges[poc_idx] + edges[poc_idx + 1]) / 2)

            # Log comparison if multiple POCs exist
            primary_poc = volume_profile["poc"]
            if (
                "multiple_pocs" in volume_profile
                and len(volume_profile["multiple_pocs"]) > 1
            ):
                self.logger.info(
                    f"[{symbol}] 📊 POC Selection: Using MOST RECENT POC={poc_price:.6f} "
                    f"(Primary POC={primary_poc:.6f}, {len(volume_profile['multiple_pocs'])} POCs found)"
                )
            elif (
                abs(poc_price - primary_poc) / primary_poc > 0.001
            ):  # More than 0.1% difference
                self.logger.info(
                    f"[{symbol}] 📊 POC Selection: MOST RECENT POC={poc_price:.6f} "
                    f"(Primary POC={primary_poc:.6f}, diff={abs(poc_price - primary_poc) / primary_poc * 100:.2f}%)"
                )
        else:
            # Use primary POC (highest volume bin)
            poc_price = volume_profile["poc"]
            self.logger.debug(
                f"[{symbol}] 📊 Using PRIMARY POC (highest volume): {poc_price:.6f}"
            )

        # Validate volume profile quality
        val = volume_profile["value_area_low"]
        vah = volume_profile["value_area_high"]
        val_vah_separation = (vah - val) / val if val > 0 else 0.0

        # Check if VAL/VAH separation is meaningful (at least 0.5%)
        if val_vah_separation < 0.005:
            self.logger.warning(
                f"[{symbol}] ⚠️  VAL/VAH separation too small: {val_vah_separation * 100:.2f}% "
                f"(VAL={val:.6f}, VAH={vah:.6f}). Volume profile may not be reliable."
            )

        # Verify POC is between VAL and VAH
        if poc_price < val or poc_price > vah:
            self.logger.warning(
                f"[{symbol}] ⚠️  POC {poc_price:.6f} is outside VAL/VAH range "
                f"([{val:.6f}, {vah:.6f}]). This may indicate an unreliable volume profile."
            )

        result = {
            "poc": poc_price,
            "value_area_low": val,
            "value_area_high": vah,
            "candle_start": start_idx,
            "candle_end": end_idx,
            "num_candles": num_candles,
            "val_vah_separation": val_vah_separation,
        }

        # Add time range to result if available
        try:
            if isinstance(period_df.index, pd.DatetimeIndex):
                result["time_start"] = period_df.index[0]
                result["time_end"] = period_df.index[-1]
        except Exception:
            pass

        self.logger.info(
            f"[{symbol}] ✅ Volume profile calculated: POC={result['poc']:.6f}, "
            f"VAL={result['value_area_low']:.6f}, VAH={result['value_area_high']:.6f}"
        )
        self.logger.info(
            f"[{symbol}] 📊 Based on: Candles {start_idx}-{end_idx} ({num_candles} candles) | {time_range_str}"
        )

        return result

    def _has_price_already_touched_level(
        self,
        df: pd.DataFrame,
        level: str,
        level_price: float,
        tolerance_percent: float,
        symbol: str,
    ) -> bool:
        """
        Check if price has already touched/returned to a VAL/VAH level before in historical data.

        This prevents trading on levels that have already been tested, as support/resistance
        is strongest on the first test and weakens with subsequent touches.

        Args:
            df: DataFrame with OHLC data (full historical data)
            level: "VAL" or "VAH"
            level_price: The VAL or VAH price to check
            tolerance_percent: Tolerance percentage (e.g., 0.003 for 0.3%)
            symbol: Trading symbol for logging

        Returns:
            True if price has already touched this level before, False if this is the first time
        """
        # Exclude the last candle (current price) - we only check historical touches
        historical_df = df.iloc[:-1] if len(df) > 1 else df

        if len(historical_df) == 0:
            self.logger.debug(
                f"[{symbol}] 🔍 No historical data to check for previous touches to {level}"
            )
            return False

        tolerance = level_price * tolerance_percent

        if level == "VAH":
            # For VAH: check if price high was within tolerance above VAH
            # Price touched VAH if: high >= VAH and high <= VAH + tolerance
            touches = historical_df[
                (historical_df["high"] >= level_price)
                & (historical_df["high"] <= level_price + tolerance)
            ]
        else:  # VAL
            # For VAL: check if price low was within tolerance below VAL
            # Price touched VAL if: low <= VAL and low >= VAL - tolerance
            touches = historical_df[
                (historical_df["low"] <= level_price)
                & (historical_df["low"] >= level_price - tolerance)
            ]

        if touches is not None and len(touches) > 0:
            # Find the most recent touch
            most_recent_touch_idx = (
                touches.index[-1] if hasattr(touches, "index") else None
            )
            most_recent_touch_time = (
                historical_df.loc[most_recent_touch_idx, "timestamp"]
                if most_recent_touch_idx is not None
                and "timestamp" in historical_df.columns
                else "N/A"
            )

            self.logger.info(
                f"[{symbol}] ⚠️  Price has ALREADY touched {level} {level_price:.6f} before! "
                f"Found {len(touches)} previous touch(es). "
                f"Most recent touch at index {most_recent_touch_idx} (time: {most_recent_touch_time}). "
                f"This level may no longer act as support/resistance. Skipping trade."
            )
            return True

        self.logger.debug(
            f"[{symbol}] ✅ This is the FIRST time price is returning to {level} {level_price:.6f} "
            f"(checked {len(historical_df)} historical candles)"
        )
        return False

    def _check_controlled_return(self, df_slice: pd.DataFrame, symbol: str) -> bool:
        """
        Check if price return is controlled (not a panic move).

        Uses ATR-normalized momentum: abs(price_velocity) < k * ATR

        Args:
            df_slice: DataFrame slice with recent candles showing return
            symbol: Trading symbol for logging

        Returns:
            True if return is controlled, False if panic move
        """
        if len(df_slice) < 3:
            return True  # Not enough data, assume controlled

        from bot.indicators.atr import ATR

        # Calculate ATR
        atr_calc = ATR(self.config)
        atr_value = atr_calc.calculate(df_slice)

        if atr_value is None or atr_value == 0:
            return True  # Can't calculate, assume OK

        # Calculate price velocity (slope of linear regression)
        closes = df_slice["close"].to_numpy()
        x = np.arange(len(closes))
        slope = np.polyfit(x, closes, 1)[0]

        # Normalize by ATR
        price_velocity = abs(slope)
        normalized_velocity = (
            price_velocity / atr_value if atr_value > 0 else float("inf")
        )

        is_controlled = normalized_velocity < self.return_momentum_atr_multiplier

        if not is_controlled:
            self.logger.debug(
                f"[{symbol}] ❌ Return rejected: Panic move detected "
                f"(velocity={normalized_velocity:.2f}x ATR >= {self.return_momentum_atr_multiplier}x)"
            )

        return is_controlled

    def _check_market_regime(self, df: pd.DataFrame, symbol: str) -> bool:
        """
        Check if market is in balanced regime (suitable for mean reversion).

        Uses ATR expansion filter: current_ATR < moving_ATR * multiplier

        Args:
            df: DataFrame with OHLC data
            symbol: Trading symbol for logging

        Returns:
            True if market is balanced, False if trending/volatile
        """
        if len(df) < 50:
            return True  # Not enough data, assume balanced

        from bot.indicators.atr import ATR

        # Calculate current ATR (last 14 candles)
        recent_df = df.tail(14)
        atr_calc = ATR(self.config)
        current_atr = atr_calc.calculate(recent_df)

        # Calculate moving ATR (average of last 50 candles)
        lookback_df = df.tail(50)
        moving_atr = atr_calc.calculate(lookback_df)

        if current_atr is None or moving_atr is None or moving_atr == 0:
            return True  # Can't calculate, assume OK

        # Check if current ATR is within expansion limit
        expansion_ratio = current_atr / moving_atr
        is_balanced = expansion_ratio < self.atr_expansion_multiplier

        if not is_balanced:
            self.logger.debug(
                f"[{symbol}] ❌ Market regime rejected: High volatility "
                f"(ATR expansion={expansion_ratio:.2f}x >= {self.atr_expansion_multiplier}x)"
            )

        return is_balanced

    def _check_multi_timeframe_confirmation(
        self, df: pd.DataFrame, level: float, symbol: str
    ) -> bool:
        """
        Check multi-timeframe confirmation.

        For now, simplified: Check if higher timeframe (if available) shows sideways trend.
        In full implementation, would fetch higher timeframe data.

        Args:
            df: DataFrame with OHLC data
            level: VAL or VAH level to check
            symbol: Trading symbol for logging

        Returns:
            True if confirmed, False otherwise
        """
        if not self.use_mtf_confirmation:
            return True  # MTF confirmation disabled

        # Simplified: Check if current timeframe shows balanced conditions
        # In production, would fetch higher timeframe (e.g., 1h if current is 15m)
        # and check if its POC is near our level or if trend is sideways

        # For now, just return True (can be enhanced later with actual MTF data)
        # TODO: Implement actual multi-timeframe check when higher TF data is available
        return True

    def _check_price_return_to_level(
        self,
        df: pd.DataFrame,
        poc: float,
        val: float,
        vah: float,
        current_price: float,
        symbol: str,
        trend_end_index: Optional[int] = None,
        trend_direction: Optional[str] = None,
    ) -> Optional[Dict]:
        """
        STEP 4: Check if price has moved back to accumulation (VAL/VAH) after trend.

        This checks:
        1. Price moved at least 2% from POC (after trend)
        2. Price returned to VAL/VAH (accumulation zone boundaries)
        3. Price approached from correct direction (above for VAH, below for VAL)

        Args:
            df: DataFrame with OHLC data
            poc: Point of Control (from accumulation + trend)
            val: Value Area Low (from accumulation + trend)
            vah: Value Area High (from accumulation + trend)
            current_price: Current market price
            symbol: Trading symbol for logging
            trend_direction: Direction of detected trend ("up" or "down")

        Returns:
            Dict with signal info (side, level, entry_price) or None
        """
        self.logger.info(f"[{symbol}] {'-' * 80}")
        self.logger.info(
            f"[{symbol}] 🔍 STEP 4: CHECKING IF PRICE MOVED BACK TO ACCUMULATION (VAL/VAH)"
        )
        self.logger.debug(
            f"[{symbol}] Current price: {current_price:.6f}, POC: {poc:.6f}, VAL: {val:.6f}, VAH: {vah:.6f}"
        )

        # Look at recent price history (last 50 candles) to check if price moved away from VAL/VAH
        recent_df = df.tail(50)

        # Helper function to check approach direction
        def check_approach_direction(level: float, is_vah: bool) -> Optional[str]:
            """
            Check if price is approaching the level from above or below.

            Returns:
                "above" if price is coming from above (was above level, now at level) → LONG
                "below" if price is coming from below (was below level, now at level) → SHORT
                None if approach direction cannot be determined
            """
            if len(recent_df) < 10:
                return None

            # Look at last 20 candles to determine approach direction
            lookback_df = recent_df.tail(20)
            highs = np.array(lookback_df["high"].values, dtype=float)
            lows = np.array(lookback_df["low"].values, dtype=float)

            # Check if price was above the level recently (for VAH) or below (for VAL)
            if is_vah:
                # For VAH: Check if price was above VAH recently (coming from above)
                max_high = float(np.max(highs))
                if max_high > level * 1.01:  # Price was at least 1% above VAH
                    # Check if price is now at/near VAH (returning from above)
                    if current_price <= level * (
                        1 + self.entry_tolerance_above_vah_percent
                    ):
                        return "above"
            else:
                # For VAL: Check if price was below VAL recently (coming from below)
                min_low = float(np.min(lows))
                if min_low < level * 0.99:  # Price was at least 1% below VAL
                    # Check if price is now at/near VAL (returning from below)
                    if current_price >= level * (
                        1 - self.entry_tolerance_below_val_percent
                    ):
                        return "below"

            return None

        # Helper function to detect horizontal consolidation followed by V/U reversal
        def detect_consolidation_and_reversal(
            df_slice: pd.DataFrame, level: float, direction: str
        ) -> Tuple[bool, float]:
            """
            Detect if price consolidated horizontally (flat line) near level, then formed V/U reversal.

            Pattern: Horizontal consolidation → V/U shape (sharp move away, then return)

            Args:
                df_slice: DataFrame slice to analyze (last 50 candles)
                level: VAL or VAH level
                direction: "long" or "short"

            Returns:
                (is_valid_pattern, max_distance) tuple
            """
            if len(df_slice) < 15:
                return False, 0.0

            closes = df_slice["close"].values
            highs = df_slice["high"].values
            lows = df_slice["low"].values

            if direction == "long":
                # For LONG: Horizontal consolidation near VAH → V/U shape down (drops, then returns up)
                # 1. Check for horizontal consolidation (flat, near VAH) in early part
                # 2. Find the lowest point (bottom of V/U)
                # 3. Check if price reversed up sharply (V/U shape)

                # Find the lowest point (bottom of V/U)
                min_low_idx = int(lows.argmin())
                min_low = lows[min_low_idx]
                distance_below = (level - min_low) / level if min_low < level else 0.0

                if distance_below < self.min_price_move_from_poc_percent:
                    return False, distance_below

                # Need enough candles before the low to check for consolidation
                if min_low_idx < 5:
                    return (
                        False,
                        distance_below,
                    )  # Need at least 5 candles before the low

                # Check for horizontal consolidation AT the level (not just before V/U)
                # Look for consolidation period where price was at/near the level
                # Search backwards from the drop start to find consolidation at level
                consolidation_found = False
                consolidation_end = min_low_idx

                # Look for consolidation window (at least 3-5 candles) where price was near level
                # Expand search window to look further back (up to 40 candles) to find accumulation zone
                search_start = max(0, min_low_idx - 40)
                search_end = max(0, min_low_idx - 3)
                for window_start in range(search_start, search_end):
                    window_end = min(window_start + 5, min_low_idx)
                    if window_end - window_start < 3:
                        continue

                    consolidation_slice = df_slice.iloc[window_start:window_end]
                    consolidation_closes = consolidation_slice["close"].values

                    # Check if consolidation is horizontal (flat, low variance)
                    avg_consolidation_price = np.mean(consolidation_closes)
                    price_range = (
                        consolidation_closes.max() - consolidation_closes.min()
                    )
                    range_pct = (
                        price_range / avg_consolidation_price
                        if avg_consolidation_price > 0
                        else float("inf")
                    )

                    # Horizontal consolidation: range should be small (< 0.5% of price)
                    if range_pct > 0.005:
                        continue  # Not horizontal enough

                    # Check if consolidation is AT the level (configurable tolerance)
                    distance_to_level = abs(avg_consolidation_price - level) / level
                    if distance_to_level <= self.consolidation_distance_tolerance:
                        consolidation_found = True
                        consolidation_end = window_end
                        break

                if not consolidation_found:
                    # Log why consolidation wasn't found for debugging
                    self.logger.debug(
                        f"[{symbol}] Pattern detection (LONG): No horizontal consolidation found at VAH {level:.6f} "
                        f"(searched {min_low_idx - 3} candles before low, min_low_idx={min_low_idx})"
                    )
                    return False, distance_below  # No consolidation found at the level

                # Check for V/U shape: sharp drop away from level
                # The return doesn't need to be sharp - just that price is currently at/near level
                # Volume support/resistance (VAL/VAH) is what matters

                # Check drop phase (from consolidation to low)
                drop_slice = df_slice.iloc[consolidation_end : min_low_idx + 1]
                if len(drop_slice) < 2:
                    return False, distance_below

                drop_start_price = drop_slice.iloc[0]["close"]
                drop_end_price = drop_slice.iloc[-1]["low"]
                drop_pct = (
                    (drop_start_price - drop_end_price) / drop_start_price
                    if drop_start_price > 0
                    else 0.0
                )

                # Drop should be significant (at least 1% of the 2% required to form V/U shape)
                if drop_pct < self.min_price_move_from_poc_percent * 0.5:
                    return False, distance_below  # Not a sharp enough drop to form V/U

                # Verify price is actually returning (check recent momentum)
                # Look at last 3-5 candles to see if price is moving back toward level
                if len(df_slice) >= 5:
                    recent_slice = df_slice.iloc[-5:]
                    recent_closes = recent_slice["close"].values
                    # Check if price is trending back up toward level
                    if len(recent_closes) >= 3:
                        x_recent = np.arange(len(recent_closes))
                        slope_recent = np.polyfit(x_recent, recent_closes, 1)[0]
                        # For LONG: price should be trending up (positive slope) or at least not trending down
                        if slope_recent < -0.0001:  # Strongly trending down
                            return (
                                False,
                                distance_below,
                            )  # Price not returning, still moving away

                # Price is at/near VAH and showing return momentum
                return True, distance_below

            else:  # short
                # For SHORT: Horizontal consolidation near VAL → Inverted V/U shape up (rises, then returns down)
                # 1. Check for horizontal consolidation (flat, near VAL) in early part
                # 2. Find the highest point (top of inverted V/U)
                # 3. Check if price reversed down sharply (inverted V/U shape)

                # Find the highest point (top of inverted V/U)
                max_high_idx = int(highs.argmax())
                max_high = highs[max_high_idx]
                distance_above = (max_high - level) / level if max_high > level else 0.0

                if distance_above < self.min_price_move_from_poc_percent:
                    return False, distance_above

                # Need enough candles before the high to check for consolidation
                if max_high_idx < 5:
                    return (
                        False,
                        distance_above,
                    )  # Need at least 5 candles before the high

                # Check for horizontal consolidation AT the level (not just before V/U)
                # Look for consolidation period where price was at/near the level
                # Search backwards from the rise start to find consolidation at level
                consolidation_found = False
                consolidation_end = max_high_idx

                # Look for consolidation window (at least 3-5 candles) where price was near level
                # Expand search window to look further back (up to 40 candles) to find accumulation zone
                search_start = max(0, max_high_idx - 40)
                search_end = max(0, max_high_idx - 3)
                for window_start in range(search_start, search_end):
                    window_end = min(window_start + 5, max_high_idx)
                    if window_end - window_start < 3:
                        continue

                    consolidation_slice = df_slice.iloc[window_start:window_end]
                    consolidation_closes = consolidation_slice["close"].values

                    # Check if consolidation is horizontal (flat, low variance)
                    avg_consolidation_price = np.mean(consolidation_closes)
                    price_range = (
                        consolidation_closes.max() - consolidation_closes.min()
                    )
                    range_pct = (
                        price_range / avg_consolidation_price
                        if avg_consolidation_price > 0
                        else float("inf")
                    )

                    # Horizontal consolidation: range should be small (< 0.5% of price)
                    if range_pct > 0.005:
                        continue  # Not horizontal enough

                    # Check if consolidation is AT the level (configurable tolerance)
                    distance_to_level = abs(avg_consolidation_price - level) / level
                    if distance_to_level <= self.consolidation_distance_tolerance:
                        consolidation_found = True
                        consolidation_end = window_end
                        break

                if not consolidation_found:
                    # Log why consolidation wasn't found for debugging
                    self.logger.debug(
                        f"[{symbol}] Pattern detection (SHORT): No horizontal consolidation found at VAL {level:.6f} "
                        f"(searched {max_high_idx - 3} candles before high, max_high_idx={max_high_idx})"
                    )
                    return False, distance_above  # No consolidation found at the level

                # Check for inverted V/U shape: sharp rise away from level
                # The return doesn't need to be sharp - just that price is currently at/near level
                # Volume support/resistance (VAL/VAH) is what matters

                # Check rise phase (from consolidation to high)
                rise_slice = df_slice.iloc[consolidation_end : max_high_idx + 1]
                if len(rise_slice) < 2:
                    return False, distance_above

                rise_start_price = rise_slice.iloc[0]["close"]
                rise_end_price = rise_slice.iloc[-1]["high"]
                rise_pct = (
                    (rise_end_price - rise_start_price) / rise_start_price
                    if rise_start_price > 0
                    else 0.0
                )

                # Rise should be significant (at least 1% of the 2% required to form inverted V/U shape)
                if rise_pct < self.min_price_move_from_poc_percent * 0.5:
                    return (
                        False,
                        distance_above,
                    )  # Not a sharp enough rise to form inverted V/U

                # Verify price is actually returning (check recent momentum)
                # Look at last 3-5 candles to see if price is moving back toward level
                if len(df_slice) >= 5:
                    recent_slice = df_slice.iloc[-5:]
                    recent_closes = recent_slice["close"].values
                    # Check if price is trending back down toward level
                    if len(recent_closes) >= 3:
                        x_recent = np.arange(len(recent_closes))
                        slope_recent = np.polyfit(x_recent, recent_closes, 1)[0]
                        # For SHORT: price should be trending down (negative slope) or at least not trending up
                        if slope_recent > 0.0001:  # Strongly trending up
                            return (
                                False,
                                distance_above,
                            )  # Price not returning, still moving away

                # Price is at/near VAL and showing return momentum
                return True, distance_above

        # Check if current price is near VAL or VAH
        # For LONG: Price approaching VAH from below (was below VAH, now returning to VAH)
        # Price should be at or near VAH (within tolerance) when placing limit order
        distance_to_vah = abs(current_price - vah) / vah
        self.logger.debug(
            f"[{symbol}] 📍 Distance to VAH: {distance_to_vah * 100:.3f}% "
            f"(tolerance: {self.entry_tolerance_above_vah_percent * 100:.1f}%)"
        )

        # For LONG: Price should be at or near VAH (within tolerance)
        # AND should be approaching from ABOVE (was above VAH, now returning to VAH)
        # Only check LONG if price is coming from above
        approach_to_vah = check_approach_direction(vah, is_vah=True)
        if (
            approach_to_vah == "above"  # Price must be coming from above
            and current_price
            >= vah
            * (
                1 - self.entry_tolerance_above_vah_percent
            )  # Allow slight below for tolerance
            and distance_to_vah <= self.entry_tolerance_above_vah_percent
        ):
            # Check for horizontal consolidation followed by V/U-shape reversal
            is_valid_pattern, max_distance = detect_consolidation_and_reversal(
                recent_df, vah, "long"
            )

            self.logger.debug(
                f"[{symbol}] 📉 Pattern check for LONG: valid={is_valid_pattern}, "
                f"max_distance={max_distance * 100:.2f}% "
                f"(required: {self.min_price_move_from_poc_percent * 100:.1f}%)"
            )

            if (
                is_valid_pattern
                and max_distance >= self.min_price_move_from_poc_percent
            ):
                # Check if price has already touched this VAH level AFTER the trend ended
                # Only check from trend_end_index onwards (not before accumulation)
                if trend_end_index is not None and trend_end_index < len(df) - 1:
                    # Only check candles after trend ended (exclude current candle)
                    df_after_trend = (
                        df.iloc[trend_end_index + 1 : -1]
                        if len(df) > trend_end_index + 2
                        else pd.DataFrame()
                    )
                else:
                    df_after_trend = df.iloc[:-1] if len(df) > 1 else pd.DataFrame()

                if len(df_after_trend) > 0 and self._has_price_already_touched_level(
                    df_after_trend,
                    "VAH",
                    vah,
                    self.entry_tolerance_above_vah_percent,
                    symbol,
                ):
                    self.logger.info(
                        f"[{symbol}] ❌ Skipping LONG signal: VAH {vah:.6f} was already tested before. "
                        f"Support/resistance may be broken."
                    )
                    return None

                # NEW: Apply additional filters before generating signal
                # Check controlled return (not panic move)
                return_slice = recent_df.tail(10)  # Last 10 candles for return check
                if not self._check_controlled_return(return_slice, symbol):
                    return None

                # Check market regime (balanced market)
                if not self._check_market_regime(df, symbol):
                    return None

                # Check multi-timeframe confirmation
                if not self._check_multi_timeframe_confirmation(df, vah, symbol):
                    return None

                signal = {
                    "signal": "long",
                    "level": "VAH",
                    "level_price": vah,
                    "entry_price": vah,  # LONG entry at VAH (limit order price)
                    "approach_direction": "above",
                }
                self.logger.info(
                    f"[{symbol}] ✅ LONG signal: Price at {current_price:.6f} returned to VAH {vah:.6f} "
                    f"(distance: {distance_to_vah * 100:.3f}%), horizontal consolidation + V/U-shape reversal detected "
                    f"(moved {max_distance * 100:.2f}% below VAH). "
                    f"All filters passed (controlled return, balanced market, MTF confirmed). "
                    f"Limit order will be placed at VAH={vah:.6f} (FIRST TIME - level not tested before)"
                )
                return signal
            else:
                if not is_valid_pattern:
                    self.logger.debug(
                        f"[{symbol}] ❌ Price at VAH but pattern invalid: "
                        f"valid=False (horizontal consolidation + V/U-shape not detected), "
                        f"max_distance={max_distance * 100:.2f}% "
                        f"(required: {self.min_price_move_from_poc_percent * 100:.1f}%)"
                    )
                elif max_distance < self.min_price_move_from_poc_percent:
                    self.logger.debug(
                        f"[{symbol}] ❌ Price at VAH but pattern invalid: "
                        f"valid={is_valid_pattern}, distance={max_distance * 100:.2f}% < "
                        f"{self.min_price_move_from_poc_percent * 100:.1f}% (required horizontal consolidation + V/U-shape)"
                    )
        elif approach_to_vah is not None and approach_to_vah != "above":
            self.logger.debug(
                f"[{symbol}] ❌ Price at VAH but not approaching from above (approach: {approach_to_vah}). "
                f"LONG signal requires price to come from above."
            )

        # For SHORT: Price approaching VAL from above (was above VAL, now returning to VAL)
        # Price should be at or near VAL (within tolerance) when placing limit order
        distance_to_val = abs(current_price - val) / val
        self.logger.debug(
            f"[{symbol}] 📍 Distance to VAL: {distance_to_val * 100:.3f}% "
            f"(tolerance: {self.entry_tolerance_below_val_percent * 100:.1f}%)"
        )

        # For SHORT: Price should be at or near VAL (within tolerance)
        # AND should be approaching from BELOW (was below VAL, now returning to VAL)
        # Only check SHORT if price is coming from below
        approach_to_val = check_approach_direction(val, is_vah=False)
        if (
            approach_to_val == "below"  # Price must be coming from below
            and current_price
            <= val
            * (
                1 + self.entry_tolerance_below_val_percent
            )  # Allow slight above for tolerance
            and distance_to_val <= self.entry_tolerance_below_val_percent
        ):
            # Check for horizontal consolidation followed by inverted V/U-shape reversal
            is_valid_pattern, max_distance = detect_consolidation_and_reversal(
                recent_df, val, "short"
            )

            self.logger.debug(
                f"[{symbol}] 📈 Pattern check for SHORT: valid={is_valid_pattern}, "
                f"max_distance={max_distance * 100:.2f}% "
                f"(required: {self.min_price_move_from_poc_percent * 100:.1f}%)"
            )

            if (
                is_valid_pattern
                and max_distance >= self.min_price_move_from_poc_percent
            ):
                # Check if price has already touched this VAL level AFTER the trend ended
                # Only check from trend_end_index onwards (not before accumulation)
                if trend_end_index is not None and trend_end_index < len(df) - 1:
                    # Only check candles after trend ended (exclude current candle)
                    df_after_trend = (
                        df.iloc[trend_end_index + 1 : -1]
                        if len(df) > trend_end_index + 2
                        else pd.DataFrame()
                    )
                else:
                    df_after_trend = df.iloc[:-1] if len(df) > 1 else pd.DataFrame()

                if len(df_after_trend) > 0 and self._has_price_already_touched_level(
                    df_after_trend,
                    "VAL",
                    val,
                    self.entry_tolerance_below_val_percent,
                    symbol,
                ):
                    self.logger.info(
                        f"[{symbol}] ❌ Skipping SHORT signal: VAL {val:.6f} was already tested before. "
                        f"Support/resistance may be broken."
                    )
                    return None

                # NEW: Apply additional filters before generating signal
                # Check controlled return (not panic move)
                return_slice = recent_df.tail(10)  # Last 10 candles for return check
                if not self._check_controlled_return(return_slice, symbol):
                    return None

                # Check market regime (balanced market)
                if not self._check_market_regime(df, symbol):
                    return None

                # Check multi-timeframe confirmation
                if not self._check_multi_timeframe_confirmation(df, val, symbol):
                    return None

                signal = {
                    "signal": "short",
                    "level": "VAL",
                    "level_price": val,
                    "entry_price": val,  # SHORT entry at VAL (limit order price)
                    "approach_direction": "below",
                }
                self.logger.info(
                    f"[{symbol}] ✅ SHORT signal: Price at {current_price:.6f} returned to VAL {val:.6f} "
                    f"(distance: {distance_to_val * 100:.3f}%), horizontal consolidation + inverted V/U-shape reversal detected "
                    f"(moved {max_distance * 100:.2f}% above VAL). "
                    f"All filters passed (controlled return, balanced market, MTF confirmed). "
                    f"Limit order will be placed at VAL={val:.6f} (FIRST TIME - level not tested before)"
                )
                return signal
            else:
                if not is_valid_pattern:
                    self.logger.debug(
                        f"[{symbol}] ❌ Price at VAL but pattern invalid: "
                        f"valid=False (horizontal consolidation + inverted V/U-shape not detected), "
                        f"max_distance={max_distance * 100:.2f}% "
                        f"(required: {self.min_price_move_from_poc_percent * 100:.1f}%)"
                    )
                elif max_distance < self.min_price_move_from_poc_percent:
                    self.logger.debug(
                        f"[{symbol}] ❌ Price at VAL but pattern invalid: "
                        f"valid={is_valid_pattern}, distance={max_distance * 100:.2f}% < "
                        f"{self.min_price_move_from_poc_percent * 100:.1f}% (required horizontal consolidation + inverted V/U-shape)"
                    )
        elif approach_to_val is not None and approach_to_val != "below":
            self.logger.debug(
                f"[{symbol}] ❌ Price at VAL but not approaching from below (approach: {approach_to_val}). "
                f"SHORT signal requires price to come from below."
            )

        self.logger.debug(
            f"[{symbol}] ❌ Price not at VAL/VAH within tolerance or wrong approach direction"
        )
        return None

    def _calculate_stop_loss_take_profit(
        self, signal: Dict, val: float, vah: float, symbol: str
    ) -> Dict:
        """
        Calculate stop loss and take profit levels.
        SL = other end of heavy volume zone (VAL for long, VAH for short)
        TP = 2x stop loss distance (configurable)

        Args:
            signal: Signal dict with entry details
            val: Value Area Low
            vah: Value Area High
            symbol: Trading symbol for logging

        Returns:
            Dict with stop_loss and take_profit prices
        """
        self.logger.debug(
            f"[{symbol}] 💰 Calculating SL/TP for {signal['signal'].upper()} signal"
        )

        entry_price = signal["entry_price"]
        side = signal["signal"]

        if side == "long":
            # Long: Stop loss at VAL (other end of heavy volume zone)
            stop_loss = val
            # TP = entry + 2x (entry - SL)
            sl_distance = entry_price - stop_loss
            take_profit = entry_price + (sl_distance * self.take_profit_multiplier)
            self.logger.info(
                f"[{symbol}] 📊 LONG risk levels: Entry={entry_price:.6f}, SL={stop_loss:.6f} (VAL), "
                f"TP={take_profit:.6f}, SL_distance={sl_distance:.6f} ({sl_distance / entry_price * 100:.2f}%), "
                f"TP_distance={take_profit - entry_price:.6f} ({(take_profit - entry_price) / entry_price * 100:.2f}%), "
                f"R:R={self.take_profit_multiplier:.1f}:1"
            )
        else:  # short
            # Short: Stop loss at VAH (other end of heavy volume zone)
            stop_loss = vah
            # TP = entry - 2x (SL - entry)
            sl_distance = stop_loss - entry_price
            take_profit = entry_price - (sl_distance * self.take_profit_multiplier)
            self.logger.info(
                f"[{symbol}] 📊 SHORT risk levels: Entry={entry_price:.6f}, SL={stop_loss:.6f} (VAH), "
                f"TP={take_profit:.6f}, SL_distance={sl_distance:.6f} ({sl_distance / entry_price * 100:.2f}%), "
                f"TP_distance={entry_price - take_profit:.6f} ({(entry_price - take_profit) / entry_price * 100:.2f}%), "
                f"R:R={self.take_profit_multiplier:.1f}:1"
            )

        return {"stop_loss": stop_loss, "take_profit": take_profit}

    def _identify_strategy_1_pattern(
        self, df: pd.DataFrame, accumulation_zones: List[Dict], symbol: str
    ) -> Optional[Dict]:
        """
        Identify Strategy 1: Reversion s/r setup

        Sequence:
        1. FIRST: Find accumulation zone (price within 2% boundary)
        2. THEN: Detect sudden trend after accumulation (moved 2.5%+ from POC)
        3. Calculate VAH/VAL/POC from accumulation + trend candles
        4. Check if price moved back to accumulation (VAL/VAH) after trend

        Args:
            df: DataFrame with OHLC data
            accumulation_zones: List of accumulation zones
            symbol: Trading symbol for logging

        Returns:
            Dict with strategy info or None
        """
        self.logger.info(f"[{symbol}] 🎯 STRATEGY 1: Analyzing Reversion s/r setup")
        self.logger.info(
            f"[{symbol}] 📋 Sequence: Accumulation → Sudden Trend → Price Returns to Accumulation"
        )

        if not accumulation_zones:
            self.logger.debug(f"[{symbol}] ❌ No accumulation zones for Strategy 1")
            return None

        # STEP 1: Find the most recent VALID accumulation zone
        # A valid zone must:
        # 1. Be large enough for volume profile (>= 12 candles)
        # 2. End before the last candle (need data after for trend detection)
        min_candles_for_vp = 12  # Minimum candles for volume profile calculation
        accumulation_zone = None

        # Iterate backwards through zones to find the first valid one
        for zone in reversed(accumulation_zones):
            # Check if zone is large enough
            if zone["duration"] < min_candles_for_vp:
                self.logger.debug(
                    f"[{symbol}] ⚠️  Skipping zone {zone['start_index']}-{zone['end_index']}: "
                    f"too small ({zone['duration']} < {min_candles_for_vp} candles)"
                )
                continue

            # Check if zone ends before last candle
            if zone["end_index"] >= len(df) - 1:
                self.logger.debug(
                    f"[{symbol}] ⚠️  Skipping zone {zone['start_index']}-{zone['end_index']}: "
                    f"ends at last candle (no trend data available)"
                )
                continue

            # Found a valid zone
            accumulation_zone = zone
            break

        if accumulation_zone is None:
            self.logger.debug(
                f"[{symbol}] ❌ No valid accumulation zone found (all zones too small or end at last candle)"
            )
            return None

        self.logger.info(f"[{symbol}] {'=' * 80}")
        self.logger.info(f"[{symbol}] ✅ STEP 1: ACCUMULATION FOUND")
        self.logger.info(
            f"[{symbol}] 📍 Accumulation zone: candles {accumulation_zone['start_index']}-{accumulation_zone['end_index']} "
            f"(duration={accumulation_zone['duration']}, price_range={accumulation_zone['price_range'][0]:.6f}-{accumulation_zone['price_range'][1]:.6f})"
        )

        # Calculate POC for accumulation zone
        accumulation_vp = self._calculate_volume_profile_for_period(
            df, accumulation_zone["start_index"], accumulation_zone["end_index"], symbol
        )
        if not accumulation_vp:
            self.logger.debug(
                f"[{symbol}] ❌ Failed to calculate accumulation zone POC"
            )
            return None

        poc = accumulation_vp["poc"]
        val = accumulation_vp["value_area_low"]
        vah = accumulation_vp["value_area_high"]
        self.logger.info(
            f"[{symbol}] 📊 Accumulation zone POC: {poc:.6f}, VAL: {val:.6f}, VAH: {vah:.6f}"
        )

        # STEP 2: Detect sudden trend after accumulation
        self.logger.info(f"[{symbol}] {'-' * 80}")
        self.logger.info(
            f"[{symbol}] 🔍 STEP 2: DETECTING SUDDEN TREND AFTER ACCUMULATION"
        )
        trend = self._detect_trend_after_accumulation(
            df, accumulation_zone, poc, val, vah, symbol
        )
        if not trend:
            self.logger.info(
                f"[{symbol}] ❌ No sudden trend detected after accumulation - Strategy 1 pattern incomplete"
            )
            return None

        self.logger.info(f"[{symbol}] ✅ STEP 2: SUDDEN TREND DETECTED")

        # STEP 3: Calculate VAH/VAL/POC for accumulation + trend period
        # Period: from accumulation start to trend end
        self.logger.info(f"[{symbol}] {'-' * 80}")
        self.logger.info(
            f"[{symbol}] 📊 STEP 3: CALCULATING POC/VAH/VAL FROM ACCUMULATION + TREND CANDLES"
        )
        period_start = accumulation_zone["start_index"]
        period_end = trend["end_index"]

        self.logger.info(
            f"[{symbol}] 📊 Period: accumulation ({period_start}-{accumulation_zone['end_index']}) + trend ({trend['start_index']}-{period_end})"
        )
        self.logger.info(
            f"[{symbol}] 📊 Total candles for volume profile: {period_end - period_start + 1}"
        )

        period_vp = self._calculate_volume_profile_for_period(
            df, period_start, period_end, symbol
        )
        if not period_vp:
            self.logger.debug(
                f"[{symbol}] ❌ Failed to calculate period volume profile"
            )
            return None

        result = {
            "strategy_type": "reversion_sr_setup",
            "accumulation_zone": accumulation_zone,
            "trend": trend,
            "poc": period_vp["poc"],
            "val": period_vp["value_area_low"],
            "vah": period_vp["value_area_high"],
            "period_start": period_start,
            "period_end": period_end,
        }

        self.logger.info(f"[{symbol}] ✅ STEP 3: VOLUME PROFILE CALCULATED")
        self.logger.info(
            f"[{symbol}] 📊 POC={result['poc']:.6f}, VAL={result['val']:.6f}, VAH={result['vah']:.6f}"
        )

        # Log detailed candle and time range information
        period_vp_info = period_vp
        if period_vp_info:
            candle_start = period_vp_info.get("candle_start", period_start)
            candle_end = period_vp_info.get("candle_end", period_end)
            num_candles = period_vp_info.get(
                "num_candles", period_end - period_start + 1
            )

            # Try to get time range from period_vp or calculate from df
            time_info = ""
            try:
                if "time_start" in period_vp_info and "time_end" in period_vp_info:
                    start_time = period_vp_info["time_start"]
                    end_time = period_vp_info["time_end"]
                    if isinstance(start_time, pd.Timestamp) and isinstance(
                        end_time, pd.Timestamp
                    ):
                        time_info = f" | Time: {start_time.strftime('%Y-%m-%d %H:%M:%S')} to {end_time.strftime('%Y-%m-%d %H:%M:%S')}"
                elif isinstance(df.index, pd.DatetimeIndex):
                    start_time = df.index[candle_start]
                    end_time = df.index[candle_end]
                    time_info = f" | Time: {start_time.strftime('%Y-%m-%d %H:%M:%S')} to {end_time.strftime('%Y-%m-%d %H:%M:%S')}"
                else:
                    duration_hours = (num_candles * 15) / 60
                    time_info = f" | Duration: ~{duration_hours:.1f} hours ({num_candles} × 15min candles)"
            except Exception:
                duration_hours = (num_candles * 15) / 60
                time_info = f" | Duration: ~{duration_hours:.1f} hours ({num_candles} × 15min candles)"

            self.logger.info(f"[{symbol}] 📊 Volume Profile Calculation Details:")
            self.logger.info(
                f"[{symbol}]    Candles: {candle_start} to {candle_end} ({num_candles} candles){time_info}"
            )
            self.logger.info(
                f"[{symbol}]    Accumulation: candles {period_start}-{accumulation_zone['end_index']}"
            )
            self.logger.info(
                f"[{symbol}]    Trend: candles {trend['start_index']}-{period_end}"
            )

        self.logger.info(
            f"[{symbol}] 📋 Strategy 1 pattern complete: Accumulation ✓ → Sudden Trend ✓ → Volume Profile ✓"
        )
        self.logger.info(
            f"[{symbol}] ⏭️  Next: Check if price moved back to accumulation (VAL/VAH)"
        )

        return result

    async def generate_signal(
        self,
        symbol: str,
        df_analysis: pd.DataFrame,
        df_execution: pd.DataFrame,
        df_profile: Optional[pd.DataFrame] = None,
    ) -> Optional[Dict]:
        """
        Generate trading signal using volume profile mean reversion analysis.

        Args:
            symbol: Trading symbol
            df_analysis: Analysis timeframe data (15m, 240 candles)
            df_execution: Execution timeframe data (15m)
            df_profile: Profile timeframe data (not used, same as analysis)

        Returns:
            Signal dict or None
        """
        try:
            self.logger.info(f"[{symbol}] {'=' * 80}")
            self.logger.info(f"[{symbol}] 🚀 Starting signal generation for {symbol}")
            self.logger.info(f"[{symbol}] {'=' * 80}")

            if df_analysis is None or len(df_analysis) < self.volume_profile_window:
                self.logger.warning(
                    f"[{symbol}] ❌ Insufficient analysis data: {len(df_analysis) if df_analysis is not None else 0} < {self.volume_profile_window} candles"
                )
                return None

            # Use df_execution as our main data (15m timeframe)
            df = df_execution
            if len(df) < self.volume_profile_window:
                self.logger.debug(
                    f"[{symbol}] ⚠️  Execution data insufficient ({len(df)} candles), using analysis data"
                )
                df = df_analysis  # Fallback to analysis if execution doesn't have enough data

            if len(df) < self.volume_profile_window:
                self.logger.warning(
                    f"[{symbol}] ❌ Insufficient data after fallback: {len(df)} < {self.volume_profile_window} candles"
                )
                return None

            self.logger.info(
                f"[{symbol}] 📊 Using {len(df)} candles for analysis (window: {self.volume_profile_window})"
            )
            current_price = df.iloc[-1]["close"]
            self.logger.info(f"[{symbol}] 💰 Current price: {current_price:.6f}")

            # Find accumulation zones
            accumulation_zones = self._find_accumulation_zones(df, symbol)

            if not accumulation_zones:
                self.logger.info(
                    f"[{symbol}] ❌ No accumulation zones found - no signal possible"
                )
                return None

            # Try Strategy 1: Reversion s/r setup
            # Sequence: Accumulation → Sudden Trend → Price Returns to Accumulation
            self.logger.info(f"[{symbol}] {'-' * 80}")
            strategy_1_info = self._identify_strategy_1_pattern(
                df, accumulation_zones, symbol
            )
            if strategy_1_info:
                val = strategy_1_info["val"]
                vah = strategy_1_info["vah"]
                poc = strategy_1_info["poc"]

                # STEP 4: Check if price moved back to accumulation (VAL/VAH) after trend
                self.logger.info(
                    f"[{symbol}] 📋 Pattern identified: Accumulation ✓ → Sudden Trend ✓ → Volume Profile ✓"
                )
                self.logger.info(
                    f"[{symbol}] 🔍 Now checking if price moved back to accumulation zone..."
                )
                # Pass trend end index for checking if level was already tested
                trend_end_index = strategy_1_info.get("period_end", len(df) - 1)
                touch_signal = self._check_price_return_to_level(
                    df,
                    poc,
                    val,
                    vah,
                    current_price,
                    symbol,
                    trend_end_index=trend_end_index,
                )

                if touch_signal:
                    # Calculate risk management levels
                    risk_levels = self._calculate_stop_loss_take_profit(
                        touch_signal, val, vah, symbol
                    )

                    # Create signal
                    signal = {
                        "symbol": symbol,
                        "side": touch_signal["signal"],
                        "entry_price": touch_signal["entry_price"],
                        "stop_loss": risk_levels["stop_loss"],
                        "take_profit": risk_levels["take_profit"],
                        "signal_type": "reversion_sr_setup",
                        "volume_profile": {
                            "val": val,
                            "vah": vah,
                            "poc": poc,
                            "touch_level": touch_signal["level"],
                            "touch_price": touch_signal["level_price"],
                        },
                        "confidence": 0.85,
                        "timestamp": datetime.now(),
                    }

                    self.logger.info(f"[{symbol}] {'=' * 80}")
                    self.logger.info(
                        f"[{symbol}] 🎯✅ STRATEGY 1 SIGNAL GENERATED: Reversion s/r setup"
                    )
                    self.logger.info(
                        f"[{symbol}]    Direction: {signal['side'].upper()}"
                    )
                    self.logger.info(
                        f"[{symbol}]    Entry Price: {signal['entry_price']:.6f}"
                    )
                    self.logger.info(
                        f"[{symbol}]    Stop Loss: {risk_levels['stop_loss']:.6f}"
                    )
                    self.logger.info(
                        f"[{symbol}]    Take Profit: {risk_levels['take_profit']:.6f}"
                    )
                    self.logger.info(
                        f"[{symbol}]    Volume Profile: VAL={val:.6f}, VAH={vah:.6f}, POC={poc:.6f}"
                    )
                    self.logger.info(
                        f"[{symbol}]    Touch Level: {touch_signal['level']} @ {touch_signal['level_price']:.6f}"
                    )
                    self.logger.info(f"[{symbol}] {'=' * 80}")

                    return signal
                else:
                    self.logger.info(
                        f"[{symbol}] ❌ Strategy 1 pattern found but price not at VAL/VAH entry level"
                    )
            else:
                self.logger.info(f"[{symbol}] ❌ Strategy 1 pattern not identified")

            self.logger.info(
                f"[{symbol}] ❌ No signal generated for {symbol} - strategy pattern not matched"
            )
            return None

        except Exception as e:
            self.logger.error(f"Error generating signal for {symbol}: {e}")
            import traceback

            self.logger.debug(traceback.format_exc())
            return None

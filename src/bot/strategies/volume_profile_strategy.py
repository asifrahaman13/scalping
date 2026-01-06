"""
Volume Profile Trading Strategy - MEAN REVERSION

Implements two mean reversion strategies:
1. Reversion s/r setup: Accumulation → Trend → Return to VAL/VAH
2. Reversion in Trend setup: Trend → Accumulation → Return to VAL/VAH

Uses 240 candles on 15-minute timeframe with volume profile analysis.
"""

import pandas as pd
from typing import Dict, Optional, List
from datetime import datetime
import logging


class VolumeProfileStrategy:
    """
    Volume Profile Trading Strategy - MEAN REVERSION

    Mean Reversion Logic:
    - Price approaches VAH from above → LONG (VAH acts as support)
    - Price approaches VAL from below → SHORT (VAL acts as resistance)

    Strategy 1: Reversion s/r setup
    - Find accumulation zone (price within 2% boundary)
    - Detect trend after accumulation (moved 2.5%+ from POC)
    - Calculate VAH/VAL/POC for accumulation + trend period
    - Enter when price returns to VAL/VAH after moving 2%+ from POC

    Strategy 2: Reversion in Trend setup
    - Detect sudden trend
    - Find accumulation within trend
    - Accumulation becomes support/resistance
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
        self.trend_lookback = strategy_config.get("trend_lookback", 20)
        self.use_most_recent_poc = strategy_config.get("use_most_recent_poc", True)

        # Mean reversion strategy parameters
        self.accumulation_boundary_percent = strategy_config.get(
            "accumulation_boundary_percent", 0.02
        )  # 2%
        self.trend_min_move_from_poc_percent = strategy_config.get(
            "trend_min_move_from_poc_percent", 0.025
        )  # 2.5%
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

    def _find_accumulation_zones(
        self, df: pd.DataFrame, symbol: str, lookback: Optional[int] = None
    ) -> List[Dict]:
        """
        Find accumulation zones where price consolidated within a tight range (2% boundary).

        Args:
            df: DataFrame with OHLC data
            symbol: Trading symbol for logging
            lookback: Number of candles to look back (default: accumulation_lookback)

        Returns:
            List of accumulation zones with price ranges and indices
        """
        self.logger.debug(
            f"[{symbol}] 🔍 STEP 1: Finding accumulation zones (boundary: {self.accumulation_boundary_percent * 100:.1f}%)"
        )

        if lookback is None:
            lookback = self.accumulation_lookback

        if lookback is None:
            lookback = 50  # Default fallback

        self.logger.debug(
            f"[{symbol}] 📊 Scanning {len(df)} candles with lookback={lookback}"
        )
        accumulation_zones = []
        zones_found = 0

        for i in range(lookback, len(df)):
            # Check last 'lookback' candles for consolidation
            window_df = df.iloc[i - lookback : i + 1]

            # Calculate price range (high - low) / average price
            price_range = window_df["high"].max() - window_df["low"].min()
            avg_price = window_df["close"].mean()
            range_percent = price_range / avg_price if avg_price > 0 else 0

            # Accumulation criteria: Price range < accumulation_boundary_percent (default 2%)
            if range_percent < self.accumulation_boundary_percent:
                zone_start = i - lookback
                zone_end = i

                # Check if this overlaps with existing zone
                merged = False
                for zone in accumulation_zones:
                    if (
                        zone["end_index"] >= zone_start - 5  # Allow 5 candle gap
                        and zone_start <= zone["end_index"] + 5
                    ):
                        # Extend existing zone
                        zone["end_index"] = max(zone["end_index"], zone_end)
                        zone["duration"] = zone["end_index"] - zone["start_index"] + 1
                        zone["price_range"] = [
                            min(zone["price_range"][0], window_df["low"].min()),
                            max(zone["price_range"][1], window_df["high"].max()),
                        ]
                        merged = True
                        self.logger.debug(
                            f"[{symbol}] 🔗 Merged accumulation zone: candles {zone_start}-{zone_end}, "
                            f"range={range_percent * 100:.2f}%, price={window_df['low'].min():.6f}-{window_df['high'].max():.6f}"
                        )
                        break

                if not merged:
                    zones_found += 1
                    accumulation_zones.append(
                        {
                            "start_index": zone_start,
                            "end_index": zone_end,
                            "duration": lookback + 1,
                            "price_range": [
                                window_df["low"].min(),
                                window_df["high"].max(),
                            ],
                        }
                    )
                    self.logger.debug(
                        f"[{symbol}] ✅ Found accumulation zone #{zones_found}: candles {zone_start}-{zone_end}, "
                        f"range={range_percent * 100:.2f}%, price={window_df['low'].min():.6f}-{window_df['high'].max():.6f}"
                    )

        # Filter zones that are too short (minimum 15 candles)
        before_filter = len(accumulation_zones)
        accumulation_zones = [
            zone for zone in accumulation_zones if zone["duration"] >= 15
        ]
        filtered_out = before_filter - len(accumulation_zones)

        if filtered_out > 0:
            self.logger.debug(
                f"[{symbol}] 🗑️  Filtered out {filtered_out} zone(s) with duration < 15 candles"
            )

        self.logger.info(
            f"[{symbol}] 📈 Found {len(accumulation_zones)} accumulation zone(s) after filtering"
        )
        for idx, zone in enumerate(accumulation_zones, 1):
            self.logger.debug(
                f"[{symbol}]   Zone {idx}: candles {zone['start_index']}-{zone['end_index']} "
                f"(duration={zone['duration']}), price range: {zone['price_range'][0]:.6f}-{zone['price_range'][1]:.6f}"
            )

        return accumulation_zones

    def _detect_trend_after_accumulation(
        self, df: pd.DataFrame, accumulation_zone: Dict, poc: float, symbol: str
    ) -> Optional[Dict]:
        """
        Detect if there was a trend after accumulation that moved at least 2.5% from POC.

        Args:
            df: DataFrame with OHLC data
            accumulation_zone: Accumulation zone dict
            poc: Point of Control price from accumulation zone
            symbol: Trading symbol for logging

        Returns:
            Dict with trend info (direction, end_index, max_distance) or None
        """
        self.logger.debug(
            f"[{symbol}] 🔍 STEP 2: Detecting trend after accumulation "
            f"(POC={poc:.6f}, min_move={self.trend_min_move_from_poc_percent * 100:.1f}%)"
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

        # Find maximum distance from POC and where trend actually ends
        max_distance_up = 0.0
        max_distance_down = 0.0
        max_up_index: Optional[int] = None
        max_down_index: Optional[int] = None

        # Track where trend actually ends (stops making progress in trend direction)
        trend_end_up: Optional[int] = None
        trend_end_down: Optional[int] = None
        # Track the best price reached so far in trend direction
        best_high = poc
        best_low = poc

        for idx in range(len(trend_df)):
            candle_idx = zone_end + 1 + idx
            if candle_idx >= len(df):
                break
            high = float(df.iloc[candle_idx]["high"])
            low = float(df.iloc[candle_idx]["low"])

            # Check upward movement
            distance_up = (high - poc) / poc
            if distance_up > max_distance_up:
                max_distance_up = distance_up
                max_up_index = candle_idx
                best_high = high
                # Reset trend end - we're still making progress
                trend_end_up = None
            elif max_distance_up >= self.trend_min_move_from_poc_percent:
                # We've reached max distance, check if trend ended
                # Trend ends when price stops making higher highs (consolidation/reversal)
                if trend_end_up is None:
                    # Check if this candle's high is significantly lower than best high (trend stopped)
                    if high < best_high * 0.998:  # 0.2% below best high - trend ended
                        trend_end_up = candle_idx - 1

            # Check downward movement
            distance_down = (poc - low) / poc
            if distance_down > max_distance_down:
                max_distance_down = distance_down
                max_down_index = candle_idx
                best_low = low
                # Reset trend end - we're still making progress
                trend_end_down = None
            elif max_distance_down >= self.trend_min_move_from_poc_percent:
                # We've reached max distance, check if trend ended
                # Trend ends when price stops making lower lows (consolidation/reversal)
                if trend_end_down is None:
                    # Check if this candle's low is significantly higher than best low (trend stopped)
                    if low > best_low * 1.002:  # 0.2% above best low - trend ended
                        trend_end_down = candle_idx - 1

        self.logger.debug(
            f"[{symbol}] 📈 Max distance from POC: UP={max_distance_up * 100:.2f}% (candle {max_up_index}), "
            f"DOWN={max_distance_down * 100:.2f}% (candle {max_down_index})"
        )

        # Determine trend direction based on which moved more
        if max_distance_up >= self.trend_min_move_from_poc_percent:
            # Uptrend detected - use trend end if found, otherwise use max distance
            trend_end = trend_end_up if trend_end_up is not None else max_up_index
            trend_info = {
                "direction": "up",
                "start_index": zone_end + 1,
                "end_index": trend_end if trend_end else len(df) - 1,
                "max_distance_percent": max_distance_up,
                "max_price": df.iloc[max_up_index]["high"] if max_up_index else poc,
            }
            self.logger.info(
                f"[{symbol}] ✅ UPTREND detected: moved {max_distance_up * 100:.2f}% from POC "
                f"(candles {trend_info['start_index']}-{trend_info['end_index']}, max_price={trend_info['max_price']:.6f})"
            )
            return trend_info
        elif max_distance_down >= self.trend_min_move_from_poc_percent:
            # Downtrend detected - use trend end if found, otherwise use max distance
            trend_end = trend_end_down if trend_end_down is not None else max_down_index
            trend_info = {
                "direction": "down",
                "start_index": zone_end + 1,
                "end_index": trend_end if trend_end else len(df) - 1,
                "max_distance_percent": max_distance_down,
                "min_price": df.iloc[max_down_index]["low"] if max_down_index else poc,
            }
            self.logger.info(
                f"[{symbol}] ✅ DOWNTREND detected: moved {max_distance_down * 100:.2f}% from POC "
                f"(candles {trend_info['start_index']}-{trend_info['end_index']}, min_price={trend_info['min_price']:.6f})"
            )
            return trend_info

        self.logger.debug(
            f"[{symbol}] ❌ No trend detected: max moves ({max_distance_up * 100:.2f}% up, {max_distance_down * 100:.2f}% down) "
            f"below threshold ({self.trend_min_move_from_poc_percent * 100:.1f}%)"
        )
        return None

    def _detect_sudden_trend(
        self, df: pd.DataFrame, symbol: str, lookback: Optional[int] = None
    ) -> Optional[Dict]:
        """
        Detect if there was a sudden trend in the data.

        Args:
            df: DataFrame with OHLC data
            symbol: Trading symbol for logging
            lookback: Number of candles to analyze

        Returns:
            Dict with trend info or None
        """
        self.logger.debug(
            f"[{symbol}] 🔍 STEP 2: Detecting sudden trend (lookback={lookback or self.trend_lookback}, "
            f"min_move={self.trend_min_move_from_poc_percent * 100:.1f}%)"
        )

        if lookback is None:
            lookback = self.trend_lookback

        if lookback is None:
            lookback = 20  # Default fallback

        if len(df) < lookback * 2:
            self.logger.debug(
                f"[{symbol}] ❌ Insufficient data for trend detection ({len(df)} < {lookback * 2})"
            )
            return None

        # Analyze recent candles for trend
        recent_df = df.tail(lookback)
        start_price = recent_df.iloc[0]["close"]
        end_price = recent_df.iloc[-1]["close"]
        price_change = (end_price - start_price) / start_price

        self.logger.debug(
            f"[{symbol}] 📊 Recent {lookback} candles: {start_price:.6f} → {end_price:.6f} "
            f"({price_change * 100:+.2f}%)"
        )

        # Check for significant trend (at least 2.5% move)
        if abs(price_change) >= self.trend_min_move_from_poc_percent:
            direction = "up" if price_change > 0 else "down"
            trend_info = {
                "direction": direction,
                "start_index": len(df) - lookback,
                "end_index": len(df) - 1,
                "price_change_percent": abs(price_change),
            }
            self.logger.info(
                f"[{symbol}] ✅ SUDDEN {direction.upper()}TREND detected: {abs(price_change) * 100:.2f}% move "
                f"(candles {trend_info['start_index']}-{trend_info['end_index']})"
            )
            return trend_info

        self.logger.debug(
            f"[{symbol}] ❌ No sudden trend: {abs(price_change) * 100:.2f}% move below threshold "
            f"({self.trend_min_move_from_poc_percent * 100:.1f}%)"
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
        self.logger.debug(
            f"[{symbol}] 📊 Calculating volume profile for period: candles {start_idx}-{end_idx} ({end_idx - start_idx + 1} candles)"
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

        from bot.indicators.volume_profile import VolumeProfile
        import numpy as np

        # Calculate VAL/VAH using standard volume profile
        vp = VolumeProfile(window=len(period_df), bins=24, logger=self.logger)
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

        result = {
            "poc": poc_price,
            "value_area_low": volume_profile["value_area_low"],
            "value_area_high": volume_profile["value_area_high"],
        }

        self.logger.info(
            f"[{symbol}] ✅ Volume profile calculated: POC={result['poc']:.6f}, "
            f"VAL={result['value_area_low']:.6f}, VAH={result['value_area_high']:.6f}"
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

        if len(touches) > 0:
            # Find the most recent touch
            most_recent_touch_idx = touches.index[-1]
            most_recent_touch_time = (
                historical_df.loc[most_recent_touch_idx, "timestamp"]
                if "timestamp" in historical_df.columns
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

    def _check_price_return_to_level(
        self,
        df: pd.DataFrame,
        poc: float,
        val: float,
        vah: float,
        current_price: float,
        symbol: str,
    ) -> Optional[Dict]:
        """
        Check if price has returned to VAL/VAH after moving at least 2% from POC.

        Args:
            df: DataFrame with OHLC data
            poc: Point of Control
            val: Value Area Low
            vah: Value Area High
            current_price: Current market price
            symbol: Trading symbol for logging

        Returns:
            Dict with signal info (side, level, entry_price) or None
        """
        self.logger.debug(
            f"[{symbol}] 🔍 STEP 3: Checking price return to level "
            f"(current={current_price:.6f}, POC={poc:.6f}, VAL={val:.6f}, VAH={vah:.6f})"
        )

        # Check if price moved at least min_price_move_from_poc_percent from POC
        # Look at recent price history (last 50 candles)
        recent_df = df.tail(50)

        max_distance_from_poc = 0.0
        for _, row in recent_df.iterrows():
            high = float(row["high"])
            low = float(row["low"])
            distance_up = (high - poc) / poc
            distance_down = (poc - low) / poc
            max_distance_from_poc = max(
                max_distance_from_poc, float(distance_up), float(distance_down)
            )

        self.logger.debug(
            f"[{symbol}] 📊 Max distance from POC in last 50 candles: {max_distance_from_poc * 100:.2f}% "
            f"(required: {self.min_price_move_from_poc_percent * 100:.1f}%)"
        )

        if max_distance_from_poc < self.min_price_move_from_poc_percent:
            self.logger.debug(
                f"[{symbol}] ❌ Price hasn't moved enough from POC: {max_distance_from_poc * 100:.2f}% < {self.min_price_move_from_poc_percent * 100:.1f}%"
            )
            return None  # Price hasn't moved enough from POC

        # Check if current price is near VAL or VAH
        # For LONG: Price approaching VAH from above (mean reversion)
        distance_to_vah = abs(current_price - vah) / vah
        self.logger.debug(
            f"[{symbol}] 📍 Distance to VAH: {distance_to_vah * 100:.3f}% "
            f"(tolerance: {self.entry_tolerance_above_vah_percent * 100:.1f}%)"
        )

        if (
            current_price >= vah
            and distance_to_vah <= self.entry_tolerance_above_vah_percent
        ):
            # Check if price came from above (recent high was above VAH)
            recent_high = float(recent_df["high"].max())
            self.logger.debug(
                f"[{symbol}] 📈 Recent high: {recent_high:.6f}, VAH: {vah:.6f}"
            )

            if recent_high > vah * 1.01:  # Price was at least 1% above VAH recently
                # Check if price has already touched this VAH level before
                if self._has_price_already_touched_level(
                    df, "VAH", vah, self.entry_tolerance_above_vah_percent, symbol
                ):
                    self.logger.info(
                        f"[{symbol}] ❌ Skipping LONG signal: VAH {vah:.6f} was already tested before. "
                        f"Support/resistance may be broken."
                    )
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
                    f"(distance: {distance_to_vah * 100:.3f}%), came from above (recent high: {recent_high:.6f}). "
                    f"Limit order will be placed at VAH={vah:.6f} (FIRST TIME - level not tested before)"
                )
                return signal
            else:
                self.logger.debug(
                    f"[{symbol}] ❌ Price at VAH but didn't come from above: recent_high {recent_high:.6f} "
                    f"not > {vah * 1.01:.6f}"
                )

        # For SHORT: Price approaching VAL from below (mean reversion)
        distance_to_val = abs(current_price - val) / val
        self.logger.debug(
            f"[{symbol}] 📍 Distance to VAL: {distance_to_val * 100:.3f}% "
            f"(tolerance: {self.entry_tolerance_below_val_percent * 100:.1f}%)"
        )

        if (
            current_price <= val
            and distance_to_val <= self.entry_tolerance_below_val_percent
        ):
            # Check if price came from below (recent low was below VAL)
            recent_low = float(recent_df["low"].min())
            self.logger.debug(
                f"[{symbol}] 📉 Recent low: {recent_low:.6f}, VAL: {val:.6f}"
            )

            if recent_low < val * 0.99:  # Price was at least 1% below VAL recently
                # Check if price has already touched this VAL level before
                if self._has_price_already_touched_level(
                    df, "VAL", val, self.entry_tolerance_below_val_percent, symbol
                ):
                    self.logger.info(
                        f"[{symbol}] ❌ Skipping SHORT signal: VAL {val:.6f} was already tested before. "
                        f"Support/resistance may be broken."
                    )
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
                    f"(distance: {distance_to_val * 100:.3f}%), came from below (recent low: {recent_low:.6f}). "
                    f"Limit order will be placed at VAL={val:.6f} (FIRST TIME - level not tested before)"
                )
                return signal
            else:
                self.logger.debug(
                    f"[{symbol}] ❌ Price at VAL but didn't come from below: recent_low {recent_low:.6f} "
                    f"not < {val * 0.99:.6f}"
                )

        self.logger.debug(f"[{symbol}] ❌ Price not at VAL/VAH within tolerance")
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
        1. Find accumulation zone
        2. Detect trend after accumulation (moved 2.5%+ from POC)
        3. Calculate VAH/VAL/POC for accumulation + trend period
        4. Check if price returned to VAL/VAH

        Args:
            df: DataFrame with OHLC data
            accumulation_zones: List of accumulation zones
            symbol: Trading symbol for logging

        Returns:
            Dict with strategy info or None
        """
        self.logger.info(f"[{symbol}] 🎯 STRATEGY 1: Analyzing Reversion s/r setup")

        if not accumulation_zones:
            self.logger.debug(f"[{symbol}] ❌ No accumulation zones for Strategy 1")
            return None

        # Use the most recent accumulation zone
        accumulation_zone = accumulation_zones[-1]
        self.logger.info(
            f"[{symbol}] 📍 Using most recent accumulation zone: candles {accumulation_zone['start_index']}-{accumulation_zone['end_index']} "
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
        self.logger.info(f"[{symbol}] 📊 Accumulation zone POC: {poc:.6f}")

        # Detect trend after accumulation
        trend = self._detect_trend_after_accumulation(
            df, accumulation_zone, poc, symbol
        )
        if not trend:
            self.logger.debug(
                f"[{symbol}] ❌ No trend detected after accumulation for Strategy 1"
            )
            return None

        # Calculate VAH/VAL/POC for accumulation + trend period
        # Period: from accumulation start to trend end
        period_start = accumulation_zone["start_index"]
        period_end = trend["end_index"]

        self.logger.info(
            f"[{symbol}] 📊 Calculating volume profile for full period: "
            f"accumulation ({period_start}-{accumulation_zone['end_index']}) + trend ({trend['start_index']}-{period_end})"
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

        self.logger.info(
            f"[{symbol}] ✅ Strategy 1 pattern identified: POC={result['poc']:.6f}, "
            f"VAL={result['val']:.6f}, VAH={result['vah']:.6f}"
        )

        return result

    def _identify_strategy_2_pattern(
        self, df: pd.DataFrame, accumulation_zones: List[Dict], symbol: str
    ) -> Optional[Dict]:
        """
        Identify Strategy 2: Reversion in Trend setup
        1. Detect sudden trend
        2. Find accumulation within trend
        3. Accumulation becomes support/resistance
        4. Check if price returned to VAL/VAH

        Args:
            df: DataFrame with OHLC data
            accumulation_zones: List of accumulation zones
            symbol: Trading symbol for logging

        Returns:
            Dict with strategy info or None
        """
        self.logger.info(
            f"[{symbol}] 🎯 STRATEGY 2: Analyzing Reversion in Trend setup"
        )

        # Detect sudden trend
        trend = self._detect_sudden_trend(df, symbol)
        if not trend:
            self.logger.debug(f"[{symbol}] ❌ No sudden trend detected for Strategy 2")
            return None

        # Find accumulation zones within the trend period
        trend_start = trend["start_index"]
        trend_end = trend["end_index"]

        self.logger.debug(
            f"[{symbol}] 🔍 Looking for accumulation zones within trend period: "
            f"candles {trend_start}-{trend_end}"
        )

        relevant_zones = [
            zone
            for zone in accumulation_zones
            if (zone["start_index"] >= trend_start and zone["end_index"] <= trend_end)
            or (zone["start_index"] <= trend_end and zone["end_index"] >= trend_start)
        ]

        self.logger.debug(
            f"[{symbol}] 📊 Found {len(relevant_zones)} accumulation zone(s) within trend period"
        )

        if not relevant_zones:
            self.logger.debug(
                f"[{symbol}] ❌ No accumulation zones found within trend period"
            )
            return None

        # Use the most relevant accumulation zone (closest to trend end)
        accumulation_zone = max(relevant_zones, key=lambda z: z["end_index"])
        self.logger.info(
            f"[{symbol}] 📍 Using accumulation zone within trend: candles {accumulation_zone['start_index']}-{accumulation_zone['end_index']} "
            f"(duration={accumulation_zone['duration']}, price_range={accumulation_zone['price_range'][0]:.6f}-{accumulation_zone['price_range'][1]:.6f})"
        )

        # Calculate VAH/VAL/POC for accumulation zone
        accumulation_vp = self._calculate_volume_profile_for_period(
            df, accumulation_zone["start_index"], accumulation_zone["end_index"], symbol
        )
        if not accumulation_vp:
            self.logger.debug(
                f"[{symbol}] ❌ Failed to calculate accumulation zone volume profile"
            )
            return None

        result = {
            "strategy_type": "reversion_in_trend_setup",
            "trend": trend,
            "accumulation_zone": accumulation_zone,
            "poc": accumulation_vp["poc"],
            "val": accumulation_vp["value_area_low"],
            "vah": accumulation_vp["value_area_high"],
            "period_start": accumulation_zone["start_index"],
            "period_end": accumulation_zone["end_index"],
        }

        self.logger.info(
            f"[{symbol}] ✅ Strategy 2 pattern identified: POC={result['poc']:.6f}, "
            f"VAL={result['val']:.6f}, VAH={result['vah']:.6f}"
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
            self.logger.info(f"[{symbol}] {'-' * 80}")
            strategy_1_info = self._identify_strategy_1_pattern(
                df, accumulation_zones, symbol
            )
            if strategy_1_info:
                val = strategy_1_info["val"]
                vah = strategy_1_info["vah"]
                poc = strategy_1_info["poc"]

                # Check if price returned to VAL/VAH
                touch_signal = self._check_price_return_to_level(
                    df, poc, val, vah, current_price, symbol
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

            # Try Strategy 2: Reversion in Trend setup
            self.logger.info(f"[{symbol}] {'-' * 80}")
            strategy_2_info = self._identify_strategy_2_pattern(
                df, accumulation_zones, symbol
            )
            if strategy_2_info:
                val = strategy_2_info["val"]
                vah = strategy_2_info["vah"]
                poc = strategy_2_info["poc"]

                # Check if price returned to VAL/VAH
                touch_signal = self._check_price_return_to_level(
                    df, poc, val, vah, current_price, symbol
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
                        "signal_type": "reversion_in_trend_setup",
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
                        f"[{symbol}] 🎯✅ STRATEGY 2 SIGNAL GENERATED: Reversion in Trend setup"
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
                        f"[{symbol}] ❌ Strategy 2 pattern found but price not at VAL/VAH entry level"
                    )
            else:
                self.logger.info(f"[{symbol}] ❌ Strategy 2 pattern not identified")

            self.logger.info(
                f"[{symbol}] ❌ No signal generated for {symbol} - neither strategy pattern matched"
            )
            return None

        except Exception as e:
            self.logger.error(f"Error generating signal for {symbol}: {e}")
            import traceback

            self.logger.debug(traceback.format_exc())
            return None

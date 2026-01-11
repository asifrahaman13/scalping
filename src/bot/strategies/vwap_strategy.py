"""
VWAP Trading Strategy - Anchored VWAP from Swing Points

Implements institutional fair price strategy:
- Find latest swing point (end of trend, start of new trend)
- Calculate anchored VWAP from swing point
- Enter LONG if price coming from above touches VWAP
- Enter SHORT if price coming from below touches VWAP
- Only trade in trending markets (not range markets)

Uses 5-minute candles with 500 candles lookback.
"""

import pandas as pd
import numpy as np
from typing import Dict, Optional, List
from datetime import datetime
import logging


class VWAPStrategy:
    """
    VWAP Trading Strategy - Anchored VWAP from Swing Points

    Strategy Logic:
    - Find latest swing point (clear end of trend, start of new trend)
    - Calculate anchored VWAP from swing point to current
    - Check if market is trending (not ranging)
    - LONG: Price coming from above touches anchored VWAP
    - SHORT: Price coming from below touches anchored VWAP
    """

    def __init__(self, config: dict, logger: Optional[logging.Logger] = None, api=None):
        """
        Initialize the VWAP strategy.

        Args:
            config: Bot configuration dict
            logger: Optional logger instance
            api: CoinDCX API instance
        """
        self.config = config
        self.logger = logger or logging.getLogger(__name__)
        self.api = api

        # Track distance for CSV export
        self.last_distance = None
        self.last_vwap_value = None
        self.last_swing_idx = None
        self.last_swing_price = None

        # Load strategy configuration from config.yaml
        strategy_config = config.get("strategy", {}).get("vwap_strategy", {})

        # Strategy timeframes (compatible with main.py)
        # Analysis timeframe: for swing point detection and VWAP calculation (30m)
        # Execution timeframe: for price touch detection and signal execution (5m)
        self.analysis_timeframe = strategy_config.get("analysis_timeframe", "30m")
        self.execution_timeframe = strategy_config.get("execution_timeframe", "5m")
        self.profile_timeframe = self.analysis_timeframe  # Same as analysis for VWAP
        self.timeframe = self.analysis_timeframe  # For backward compatibility
        self.lookback_candles = strategy_config.get("lookback_candles", 240)

        # Swing point detection
        self.swing_lookback = strategy_config.get(
            "swing_lookback", 20
        )  # Candles to look back for swing
        self.swing_min_move_percent = strategy_config.get(
            "swing_min_move_percent", 0.01
        )  # 1% minimum move
        self.swing_confirmation_bars = strategy_config.get(
            "swing_confirmation_bars", 3
        )  # Bars to confirm swing

        # Trend detection (to filter range markets)
        self.trend_lookback = strategy_config.get(
            "trend_lookback", 50
        )  # Candles to analyze for trend
        self.trend_min_move_percent = strategy_config.get(
            "trend_min_move_percent", 0.02
        )  # 2% minimum trend
        self.trend_adx_threshold = strategy_config.get(
            "trend_adx_threshold", 20.0
        )  # ADX > 20 for trend
        self.use_adx = strategy_config.get(
            "use_adx", False
        )  # Use ADX for trend detection

        # VWAP touch detection
        self.vwap_touch_tolerance_percent = strategy_config.get(
            "vwap_touch_tolerance_percent", 0.001
        )  # 0.1% tolerance
        self.min_approach_distance_percent = strategy_config.get(
            "min_approach_distance_percent", 0.005
        )  # 0.5% min distance
        self.opposite_break_rejection_threshold = strategy_config.get(
            "opposite_break_rejection_threshold", 0.003
        )  # 0.3% - reject if opposite break > this

        # Entry conditions
        self.entry_tolerance_percent = strategy_config.get(
            "entry_tolerance_percent", 0.002
        )  # 0.2% entry tolerance

        self.logger.info(
            f"✅ VWAP Strategy initialized: {self.timeframe}, {self.lookback_candles} candles"
        )

    async def initialize_pivot_points(self, symbols: List[str]) -> None:
        """
        Initialize pivot points for symbols (compatibility method).

        VWAP strategy doesn't use pivot points, but this method is called by main.py.
        """
        # VWAP strategy doesn't need pivot points initialization
        self.logger.debug("VWAP strategy: No pivot points initialization needed")
        pass

    def _calculate_vwap(self, df: pd.DataFrame, start_idx: int = 0) -> pd.Series:
        """
        Calculate VWAP (Volume Weighted Average Price) from start_idx to end.

        Args:
            df: DataFrame with OHLCV data
            start_idx: Starting index for VWAP calculation (0 = from beginning)

        Returns:
            Series with VWAP values
        """
        if df.empty or "volume" not in df.columns:
            return pd.Series(dtype=float)

        df_slice = df.iloc[start_idx:].copy()

        # Typical price = (high + low + close) / 3
        df_slice["typical_price"] = (
            df_slice["high"] + df_slice["low"] + df_slice["close"]
        ) / 3
        df_slice["price_volume"] = df_slice["typical_price"] * df_slice["volume"]

        # Cumulative sums
        df_slice["cum_price_volume"] = df_slice["price_volume"].cumsum()
        df_slice["cum_volume"] = df_slice["volume"].cumsum()

        # VWAP = cumulative(typical_price * volume) / cumulative(volume)
        vwap = df_slice["cum_price_volume"] / df_slice["cum_volume"]

        return vwap

    def _detect_swing_point(self, df: pd.DataFrame, symbol: str) -> Optional[int]:
        """
        Detect the most significant swing point across all candles (end of trend, start of new trend).

        Scans all 500 candles to find ALL swing points, then selects the most significant one.

        A swing point is a candle that clearly marks:
        - End of a trend (price reversal)
        - Start of a new trend (opposite direction)

        Args:
            df: DataFrame with OHLCV data (all 500 candles)
            symbol: Trading symbol for logging

        Returns:
            Index of most significant swing point candle, or None if not found
        """
        if len(df) < self.swing_lookback + self.swing_confirmation_bars:
            self.logger.debug(
                f"[{symbol}] ❌ Insufficient data for swing detection: {len(df)} < {self.swing_lookback + self.swing_confirmation_bars}"
            )
            return None

        # Use ALL candles in the dataframe (all 500)
        highs = df["high"].values
        lows = df["low"].values
        closes = df["close"].values

        # Store all detected swing points with their significance scores
        swing_points = []  # List of (index, type, move_up, move_down, significance_score)
        # Also track potential swing points that are close but don't meet threshold (for debugging)
        potential_swings = []  # List of (index, type, move_before, move_after, why_rejected)

        # Scan all candles (except edges where we can't check before/after)
        scan_start = self.swing_confirmation_bars
        scan_end = len(df) - self.swing_confirmation_bars

        self.logger.debug(
            f"[{symbol}] 🔍 Scanning all {len(df)} candles for swing points "
            f"(from index {scan_start} to {scan_end}, threshold: {self.swing_min_move_percent * 100:.2f}%)"
        )

        for i in range(scan_start, scan_end):
            # Check for swing high (potential end of uptrend, start of downtrend)
            window_start = max(0, i - self.swing_lookback)
            window_end = min(len(df), i + self.swing_confirmation_bars)

            current_high = highs[i]
            # Check if price was trending up before this point
            before_highs = np.array(highs[window_start:i], dtype=float)
            if len(before_highs) > 0:
                max_before = float(np.max(before_highs))
                move_up = (
                    (current_high - max_before) / max_before if max_before > 0 else 0
                )

                # Check if price reversed down after this point
                after_lows = np.array(lows[i:window_end], dtype=float)
                if len(after_lows) > 0:
                    min_after = float(np.min(after_lows))
                    move_down = (
                        (current_high - min_after) / current_high
                        if current_high > 0
                        else 0
                    )

                    # Track potential swing points for debugging
                    total_move = move_up + move_down
                    if (
                        total_move > 0.005
                    ):  # Track if total move > 0.5% (half of threshold)
                        window_highs = np.array(
                            highs[window_start:window_end], dtype=float
                        )
                        is_highest = current_high >= float(np.max(window_highs))
                        if not is_highest:
                            potential_swings.append(
                                (i, "HIGH", move_up, move_down, "not_highest_in_window")
                            )
                        elif move_up < self.swing_min_move_percent:
                            potential_swings.append(
                                (
                                    i,
                                    "HIGH",
                                    move_up,
                                    move_down,
                                    f"move_up_{move_up * 100:.2f}%_too_small",
                                )
                            )
                        elif move_down < self.swing_min_move_percent:
                            potential_swings.append(
                                (
                                    i,
                                    "HIGH",
                                    move_up,
                                    move_down,
                                    f"move_down_{move_down * 100:.2f}%_too_small",
                                )
                            )

                    # Swing high: significant move up before, significant move down after
                    if (
                        move_up >= self.swing_min_move_percent
                        and move_down >= self.swing_min_move_percent
                    ):
                        # Verify it's the highest point in the window
                        window_highs = np.array(
                            highs[window_start:window_end], dtype=float
                        )
                        if current_high >= float(np.max(window_highs)):
                            # Calculate significance: sum of moves (larger = more significant)
                            significance = move_up + move_down
                            swing_points.append(
                                (i, "HIGH", move_up, move_down, significance)
                            )

            # Check for swing low (potential end of downtrend, start of uptrend)
            current_low = lows[i]
            # Check if price was trending down before this point
            before_lows = np.array(lows[window_start:i], dtype=float)
            if len(before_lows) > 0:
                min_before = float(np.min(before_lows))
                move_down = (
                    (min_before - current_low) / min_before if min_before > 0 else 0
                )

                # Check if price reversed up after this point
                after_highs = np.array(highs[i:window_end], dtype=float)
                if len(after_highs) > 0:
                    max_after = float(np.max(after_highs))
                    move_up = (
                        (max_after - current_low) / current_low
                        if current_low > 0
                        else 0
                    )

                    # Track potential swing points for debugging
                    total_move = move_up + move_down
                    if (
                        total_move > 0.005
                    ):  # Track if total move > 0.5% (half of threshold)
                        window_lows = np.array(
                            lows[window_start:window_end], dtype=float
                        )
                        is_lowest = current_low <= float(np.min(window_lows))
                        if not is_lowest:
                            potential_swings.append(
                                (i, "LOW", move_down, move_up, "not_lowest_in_window")
                            )
                        elif move_down < self.swing_min_move_percent:
                            potential_swings.append(
                                (
                                    i,
                                    "LOW",
                                    move_down,
                                    move_up,
                                    f"move_down_{move_down * 100:.2f}%_too_small",
                                )
                            )
                        elif move_up < self.swing_min_move_percent:
                            potential_swings.append(
                                (
                                    i,
                                    "LOW",
                                    move_down,
                                    move_up,
                                    f"move_up_{move_up * 100:.2f}%_too_small",
                                )
                            )

                    # Swing low: significant move down before, significant move up after
                    if (
                        move_down >= self.swing_min_move_percent
                        and move_up >= self.swing_min_move_percent
                    ):
                        # Verify it's the lowest point in the window
                        window_lows = np.array(
                            lows[window_start:window_end], dtype=float
                        )
                        if current_low <= float(np.min(window_lows)):
                            # Calculate significance: sum of moves (larger = more significant)
                            significance = move_up + move_down
                            swing_points.append(
                                (i, "LOW", move_down, move_up, significance)
                            )

        if not swing_points:
            # Log potential swing points for debugging
            if potential_swings:
                # Sort by total move (descending) and show top 5
                potential_swings_sorted = sorted(
                    potential_swings, key=lambda x: x[2] + x[3], reverse=True
                )[:5]
                self.logger.info(
                    f"[{symbol}] ⚠️  No valid swing points found, but {len(potential_swings)} potential swings detected. "
                    f"Top candidates (didn't meet {self.swing_min_move_percent * 100:.2f}% threshold):"
                )
                for (
                    idx,
                    typ,
                    move_before,
                    move_after,
                    reason,
                ) in potential_swings_sorted:
                    total = move_before + move_after
                    self.logger.info(
                        f"[{symbol}]    Index {idx} ({typ}): "
                        f"move_before={move_before * 100:.2f}%, move_after={move_after * 100:.2f}%, "
                        f"total={total * 100:.2f}% - {reason}"
                    )
            else:
                self.logger.debug(
                    f"[{symbol}] ❌ No swing points detected in all {len(df)} candles "
                    f"(no potential swings found either)"
                )
            return None

        # Find the most significant swing point (highest significance score)
        most_significant = max(
            swing_points, key=lambda x: x[4]
        )  # x[4] is significance score
        swing_idx, swing_type, move_before, move_after, significance = most_significant

        self.logger.info(
            f"[{symbol}] ✅ Found {len(swing_points)} swing points. "
            f"Most significant: Swing {swing_type} at index {swing_idx} "
            f"(significance: {significance * 100:.2f}%, "
            f"move before: {move_before * 100:.2f}%, move after: {move_after * 100:.2f}%)"
        )

        # Log all swing points for debugging (top 5 most significant)
        if len(swing_points) > 1:
            sorted_swings = sorted(swing_points, key=lambda x: x[4], reverse=True)
            top_swings = sorted_swings[: min(5, len(sorted_swings))]
            self.logger.debug(
                f"[{symbol}] 📊 Top swing points: "
                + ", ".join(
                    [
                        f"idx={idx} ({typ}, sig={sig * 100:.2f}%)"
                        for idx, typ, _, _, sig in top_swings
                    ]
                )
            )

        return swing_idx

    def _is_trending_market(
        self, df: pd.DataFrame, swing_idx: int, vwap: pd.Series, symbol: str
    ) -> bool:
        """
        Check if market is trending (not ranging) using VWAP slope.

        Args:
            df: DataFrame with OHLCV data
            swing_idx: Index of swing point
            vwap: VWAP series calculated from swing point
            symbol: Trading symbol for logging

        Returns:
            True if trending, False if ranging
        """
        if swing_idx is None or swing_idx >= len(df) - 1 or len(vwap) < 10:
            return False

        # Use VWAP values from swing point to current
        vwap_values = vwap.values
        if len(vwap_values) < 10:
            self.logger.debug(
                f"[{symbol}] ❌ Insufficient VWAP data for trend detection: {len(vwap_values)} < 10"
            )
            return False

        # Calculate VWAP slope using linear regression
        # X = candle index (0, 1, 2, ...)
        # Y = VWAP value
        x = np.arange(len(vwap_values))
        y = np.array(vwap_values, dtype=float)

        # Linear regression: y = slope * x + intercept
        # slope = (n*Σxy - Σx*Σy) / (n*Σx² - (Σx)²)
        n = len(x)
        sum_x = np.sum(x)
        sum_y = np.sum(y)
        sum_xy = np.sum(x * y)
        sum_x2 = np.sum(x * x)

        denominator = n * sum_x2 - sum_x * sum_x
        if abs(denominator) < 1e-10:  # Avoid division by zero
            self.logger.debug(
                f"[{symbol}] ❌ Cannot calculate VWAP slope (denominator too small)"
            )
            return False

        slope = (n * sum_xy - sum_x * sum_y) / denominator

        # Calculate total VWAP move from start to end
        start_vwap = y[0]
        end_vwap = y[-1]
        total_move_percent = (
            abs(end_vwap - start_vwap) / start_vwap * 100 if start_vwap > 0 else 0
        )

        # Calculate slope as percentage of average VWAP per candle (for display)
        avg_vwap = np.mean(y)
        slope_percent_per_candle = (slope / avg_vwap) * 100 if avg_vwap > 0 else 0

        # Calculate minimum slope threshold per candle
        # We want at least trend_min_move_percent over the entire period
        # So minimum slope per candle = trend_min_move_percent / number_of_candles
        min_slope_per_candle_percent = (
            self.trend_min_move_percent / len(vwap_values)
        ) * 100

        # Check if VWAP is trending using SLOPE (not just total move)
        # If slope per candle is significant, it's trending
        # This works even for short periods (few candles)
        is_trending = abs(slope_percent_per_candle) >= min_slope_per_candle_percent

        # Also log the actual values for debugging
        self.logger.info(
            f"[{symbol}] 📊 VWAP slope analysis: "
            f"start={start_vwap:.6f}, end={end_vwap:.6f}, "
            f"total_move={total_move_percent:.2f}%, "
            f"slope_per_candle={slope_percent_per_candle:.4f}%, "
            f"min_slope_threshold={min_slope_per_candle_percent:.4f}%, "
            f"candles={len(vwap_values)}"
        )

        if is_trending:
            direction = "UP" if slope > 0 else "DOWN"
            self.logger.info(
                f"[{symbol}] ✅ Trending market detected: {direction} trend, "
                f"VWAP slope = {slope_percent_per_candle:.4f}% per candle "
                f"(threshold: {min_slope_per_candle_percent:.4f}% per candle, "
                f"total move = {total_move_percent:.2f}%)"
            )
        else:
            self.logger.info(
                f"[{symbol}] ❌ Ranging market: VWAP slope = {slope_percent_per_candle:.4f}% per candle "
                f"< {min_slope_per_candle_percent:.4f}% per candle "
                f"(VWAP is flat, market is ranging). "
                f"Total move = {total_move_percent:.2f}%"
            )

        return is_trending

    def _check_price_touching_vwap(
        self,
        df: pd.DataFrame,
        vwap: pd.Series,
        swing_idx: int,
        current_price: float,
        symbol: str,
        current_vwap: Optional[float] = None,
    ) -> Optional[Dict]:
        """
        Check if price moved away from VWAP and then came back to VWAP.

        Returns:
            Dict with signal info if signal generated, or None.
            Also stores distance_to_vwap in self.last_distance for tracking.
        """
        """
        Check if price moved away from VWAP and then came back to VWAP.

        Entry logic:
        - SHORT: Price moved DOWN away from VWAP, then came back UP to VWAP
        - LONG: Price moved UP away from VWAP, then came back DOWN to VWAP

        Args:
            df: DataFrame with OHLCV data (execution timeframe, e.g., 5m)
            vwap: VWAP series (from swing point to current, analysis timeframe, e.g., 30m)
            swing_idx: Index of swing point (start of VWAP, in analysis timeframe)
            current_price: Current price (from execution timeframe)
            symbol: Trading symbol for logging
            current_vwap: Current VWAP value (if provided, use this instead of last vwap value)

        Returns:
            Signal dict with 'signal' ('long' or 'short') and 'entry_price', or None
        """
        if len(vwap) == 0:
            return None

        # Use provided current_vwap or get from vwap series
        if current_vwap is None:
            current_vwap = vwap.iloc[-1]

        if current_vwap is None or current_vwap <= 0:
            return None

        distance_to_vwap = abs(current_price - current_vwap) / current_vwap

        # Store distance for CSV tracking (even if no signal)
        self.last_distance = distance_to_vwap
        self.last_vwap_value = current_vwap

        # Check if price is within touch tolerance (touching VWAP)
        if distance_to_vwap > self.vwap_touch_tolerance_percent:
            self.logger.debug(
                f"[{symbol}] ❌ Price not touching VWAP: distance = {distance_to_vwap * 100:.3f}% > "
                f"{self.vwap_touch_tolerance_percent * 100:.3f}%"
            )
            return None

        # Get price data from swing point to current (same period as VWAP)
        vwap_start_idx = swing_idx
        vwap_end_idx = len(df) - 1
        vwap_period_df = df.iloc[vwap_start_idx : vwap_end_idx + 1].copy()

        if len(vwap_period_df) < 5:
            self.logger.debug(
                f"[{symbol}] ❌ Insufficient data for price movement check: {len(vwap_period_df)} < 5"
            )
            return None

        # Get VWAP values for the same period
        vwap_values = vwap.values

        # Check price movement relative to current VWAP value (from 30m)
        # Find the maximum distance price moved away from VWAP (up or down) in 5m timeframe
        prices = vwap_period_df["close"].values
        highs = vwap_period_df["high"].values
        lows = vwap_period_df["low"].values

        # Calculate maximum distance price moved above/below current VWAP
        max_distance_above = 0.0
        max_distance_below = 0.0

        # Compare all 5m candles against the current 30m VWAP value
        for i in range(len(prices)):
            price_high = highs[i]
            price_low = lows[i]

            # Distance above VWAP
            if price_high > current_vwap:
                dist_above = (price_high - current_vwap) / current_vwap
                max_distance_above = max(max_distance_above, dist_above)

            # Distance below VWAP
            if price_low < current_vwap:
                dist_below = (current_vwap - price_low) / current_vwap
                max_distance_below = max(max_distance_below, dist_below)

        # Check if price moved away and came back
        # For LONG: Price moved UP away from VWAP (max_distance_above > threshold), then came back DOWN to VWAP
        # For SHORT: Price moved DOWN away from VWAP (max_distance_below > threshold), then came back UP to VWAP

        self.logger.debug(
            f"[{symbol}] 📊 Price movement analysis: "
            f"max_above_vwap={max_distance_above * 100:.2f}%, "
            f"max_below_vwap={max_distance_below * 100:.2f}%, "
            f"min_approach_distance={self.min_approach_distance_percent * 100:.2f}%"
        )

        # LONG signal: Price moved UP away from VWAP, then came back DOWN to VWAP
        if max_distance_above >= self.min_approach_distance_percent:
            # Check if price previously broke BELOW VWAP and moved away (opposite direction)
            # Only reject if the opposite break was more than the rejection threshold (0.3%)
            if max_distance_below >= self.opposite_break_rejection_threshold:
                self.logger.info(
                    f"[{symbol}] ❌ Skipping LONG signal: Price previously broke BELOW VWAP "
                    f"(max {max_distance_below * 100:.2f}% below, threshold: {self.opposite_break_rejection_threshold * 100:.2f}%). "
                    f"Opposite direction break occurred."
                )
            # Check if current price is at/near VWAP (came back)
            elif current_price <= current_vwap * (1 + self.entry_tolerance_percent):
                self.logger.info(
                    f"[{symbol}] ✅ LONG signal: Price moved UP away from VWAP (max {max_distance_above * 100:.2f}% above), "
                    f"then came back DOWN to VWAP ({current_vwap:.6f}) at {current_price:.6f}"
                )
                return {
                    "signal": "long",
                    "entry_price": current_vwap,  # Enter at VWAP
                    "approach_direction": "above",
                }

        # SHORT signal: Price moved DOWN away from VWAP, then came back UP to VWAP
        if max_distance_below >= self.min_approach_distance_percent:
            # Check if price previously broke ABOVE VWAP and moved away (opposite direction)
            # Only reject if the opposite break was more than the rejection threshold (0.3%)
            if max_distance_above >= self.opposite_break_rejection_threshold:
                self.logger.info(
                    f"[{symbol}] ❌ Skipping SHORT signal: Price previously broke ABOVE VWAP "
                    f"(max {max_distance_above * 100:.2f}% above, threshold: {self.opposite_break_rejection_threshold * 100:.2f}%). "
                    f"Opposite direction break occurred."
                )
            # Check if current price is at/near VWAP (came back)
            elif current_price >= current_vwap * (1 - self.entry_tolerance_percent):
                self.logger.info(
                    f"[{symbol}] ✅ SHORT signal: Price moved DOWN away from VWAP (max {max_distance_below * 100:.2f}% below), "
                    f"then came back UP to VWAP ({current_vwap:.6f}) at {current_price:.6f}"
                )
                return {
                    "signal": "short",
                    "entry_price": current_vwap,  # Enter at VWAP
                    "approach_direction": "below",
                }

        self.logger.debug(
            f"[{symbol}] ❌ Price touching VWAP but didn't move away enough: "
            f"max_above={max_distance_above * 100:.2f}%, max_below={max_distance_below * 100:.2f}%, "
            f"threshold={self.min_approach_distance_percent * 100:.2f}%"
        )
        return None

    async def generate_signal(
        self,
        symbol: str,
        df_analysis: pd.DataFrame,
        df_execution: pd.DataFrame,
        df_profile: Optional[pd.DataFrame] = None,
    ) -> Optional[Dict]:
        """
        Generate trading signal using anchored VWAP strategy.

        Args:
            symbol: Trading symbol
            df_analysis: Analysis timeframe data (5m, 500 candles)
            df_execution: Execution timeframe data (5m)
            df_profile: Profile timeframe data (not used)

        Returns:
            Signal dict or None
        """
        try:
            self.logger.info(f"[{symbol}] {'=' * 80}")
            self.logger.info(
                f"[{symbol}] 🚀 Starting VWAP signal generation for {symbol}"
            )
            self.logger.info(f"[{symbol}] {'=' * 80}")

            # Use df_analysis (30m timeframe) for swing point detection and VWAP calculation
            df_analysis_30m = df_analysis
            if df_analysis_30m is None or len(df_analysis_30m) < self.lookback_candles:
                self.logger.warning(
                    f"[{symbol}] ❌ Insufficient analysis data: {len(df_analysis_30m) if df_analysis_30m is not None else 0} < {self.lookback_candles} candles"
                )
                return None

            # Use last lookback_candles from 30m data
            df_analysis_30m = df_analysis_30m.tail(self.lookback_candles).copy()

            # Use df_execution (5m timeframe) for price touch detection
            df_execution_5m = df_execution
            if df_execution_5m is None or len(df_execution_5m) < 20:
                self.logger.warning(
                    f"[{symbol}] ❌ Insufficient execution data: {len(df_execution_5m) if df_execution_5m is not None else 0} < 20 candles"
                )
                return None

            if len(df_analysis_30m) < 50:  # Minimum required for swing detection
                self.logger.warning(
                    f"[{symbol}] ❌ Insufficient analysis data after trimming: {len(df_analysis_30m)} < 50 candles"
                )
                return None

            # Get current price from 5m execution timeframe
            current_price = df_execution_5m.iloc[-1]["close"]
            self.logger.info(f"[{symbol}] 💰 Current price (5m): {current_price:.6f}")
            self.logger.info(
                f"[{symbol}] 📊 Using {len(df_analysis_30m)} candles ({self.analysis_timeframe}) for swing/VWAP analysis"
            )
            self.logger.info(
                f"[{symbol}] 📊 Using {len(df_execution_5m)} candles ({self.execution_timeframe}) for price touch detection"
            )

            # STEP 1: Find latest swing point (using 30m data)
            self.logger.info(f"[{symbol}] {'-' * 80}")
            self.logger.info(
                f"[{symbol}] 🔍 STEP 1: Finding latest swing point ({self.analysis_timeframe})..."
            )
            swing_idx = self._detect_swing_point(df_analysis_30m, symbol)

            if swing_idx is None:
                self.logger.info(
                    f"[{symbol}] ❌ No swing point found - no signal possible"
                )
                return None

            swing_candle = df_analysis_30m.iloc[swing_idx]
            swing_price = swing_candle["close"]
            swing_high = swing_candle["high"]
            swing_low = swing_candle["low"]
            swing_open = swing_candle["open"]
            swing_volume = swing_candle["volume"]
            candles_from_current = len(df_analysis_30m) - 1 - swing_idx
            # Calculate time ago based on analysis timeframe (30m)
            timeframe_minutes = (
                int(self.analysis_timeframe.replace("m", ""))
                if "m" in self.analysis_timeframe
                else 30
            )
            minutes_ago = candles_from_current * timeframe_minutes

            # Try to get timestamp if available
            timestamp_str = ""
            if "timestamp" in swing_candle.index:
                timestamp_str = f", timestamp: {swing_candle['timestamp']}"
            elif "time" in swing_candle.index:
                timestamp_str = f", time: {swing_candle['time']}"

            self.logger.info(
                f"[{symbol}] ✅ Swing point found at index {swing_idx} "
                f"({candles_from_current} candles ago, ~{minutes_ago} minutes ago)"
            )
            self.logger.info(
                f"[{symbol}]    Swing candle details: "
                f"O={swing_open:.6f}, H={swing_high:.6f}, L={swing_low:.6f}, C={swing_price:.6f}, "
                f"Volume={swing_volume:.2f}{timestamp_str}"
            )

            # STEP 2: Calculate anchored VWAP from swing point (using 30m data)
            self.logger.info(f"[{symbol}] {'-' * 80}")
            self.logger.info(
                f"[{symbol}] 🔍 STEP 2: Calculating anchored VWAP from swing point ({self.analysis_timeframe})..."
            )
            vwap = self._calculate_vwap(df_analysis_30m, start_idx=swing_idx)

            if len(vwap) == 0:
                self.logger.warning(f"[{symbol}] ❌ Failed to calculate VWAP")
                return None

            # VWAP is calculated from swing_idx to current (inclusive) on 30m timeframe
            vwap_start_price = df_analysis_30m.iloc[swing_idx]["close"]
            current_vwap = vwap.iloc[-1]
            num_vwap_candles = len(vwap)

            self.logger.info(
                f"[{symbol}] ✅ Anchored VWAP calculated ({self.analysis_timeframe}): {current_vwap:.6f} "
                f"(from swing point at index {swing_idx}, price: {vwap_start_price:.6f}, "
                f"{num_vwap_candles} candles included)"
            )

            # Track distance even if other checks fail (for CSV export)
            distance_to_vwap = (
                abs(current_price - current_vwap) / current_vwap
                if current_vwap > 0
                else float("inf")
            )
            self.last_distance = distance_to_vwap
            self.last_vwap_value = current_vwap
            self.last_swing_idx = swing_idx
            self.last_swing_price = swing_price

            # STEP 3: Check if market is trending (not ranging) using VWAP slope (30m data)
            self.logger.info(f"[{symbol}] {'-' * 80}")
            self.logger.info(
                f"[{symbol}] 🔍 STEP 3: Checking if market is trending using VWAP slope ({self.analysis_timeframe})..."
            )
            is_trending = self._is_trending_market(
                df_analysis_30m, swing_idx, vwap, symbol
            )

            if not is_trending:
                self.logger.info(
                    f"[{symbol}] ❌ Market is ranging (VWAP is flat) - no signal (strategy only works in trending markets)"
                )
                return None

            # STEP 4: Check if price moved away from VWAP and came back (using 5m execution data)
            self.logger.info(f"[{symbol}] {'-' * 80}")
            self.logger.info(
                f"[{symbol}] 🔍 STEP 4: Checking if price moved away from VWAP and came back ({self.execution_timeframe})..."
            )
            # For price touch detection, we need to map the 30m VWAP to 5m timeframe
            # Use the current VWAP value and check against 5m price data
            touch_signal = self._check_price_touching_vwap(
                df_execution_5m, vwap, swing_idx, current_price, symbol, current_vwap
            )

            if touch_signal is None:
                self.logger.info(
                    f"[{symbol}] ❌ Price not touching VWAP or wrong approach direction"
                )
                return None

            # Calculate risk management levels (simple ATR-based)
            # Use last 20 candles from 5m execution data for ATR calculation
            atr_df = df_execution_5m.tail(20)
            if len(atr_df) >= 14:
                high_low = atr_df["high"] - atr_df["low"]
                high_close = abs(atr_df["high"] - atr_df["close"].shift(1))
                low_close = abs(atr_df["low"] - atr_df["close"].shift(1))
                true_range = pd.concat([high_low, high_close, low_close], axis=1).max(
                    axis=1
                )
                atr = true_range.mean()
            else:
                # Fallback: use 0.5% of price
                atr = current_price * 0.005

            # Stop loss: 1.5x ATR from entry
            # Take profit: 2x stop loss (risk-reward 1:2)
            if touch_signal["signal"] == "long":
                stop_loss = current_vwap - (atr * 1.5)
                take_profit = current_vwap + (atr * 1.5 * 2)
            else:  # short
                stop_loss = current_vwap + (atr * 1.5)
                take_profit = current_vwap - (atr * 1.5 * 2)

            # Create signal
            signal = {
                "symbol": symbol,
                "side": touch_signal["signal"],
                "entry_price": touch_signal["entry_price"],
                "stop_loss": stop_loss,
                "take_profit": take_profit,
                "signal_type": "vwap_anchored",
                "vwap": {
                    "value": current_vwap,
                    "swing_index": swing_idx,
                    "swing_price": swing_price,
                    "approach_direction": touch_signal["approach_direction"],
                },
                "confidence": 0.80,
                "timestamp": datetime.now(),
            }

            self.logger.info(f"[{symbol}] {'=' * 80}")
            self.logger.info(f"[{symbol}] 🎯✅ VWAP SIGNAL GENERATED")
            self.logger.info(f"[{symbol}]    Direction: {signal['side'].upper()}")
            self.logger.info(f"[{symbol}]    Entry Price: {signal['entry_price']:.6f}")
            self.logger.info(f"[{symbol}]    Stop Loss: {stop_loss:.6f}")
            self.logger.info(f"[{symbol}]    Take Profit: {take_profit:.6f}")
            self.logger.info(f"[{symbol}]    VWAP: {current_vwap:.6f}")
            self.logger.info(
                f"[{symbol}]    Swing Point: index {swing_idx}, price {swing_price:.6f}"
            )
            self.logger.info(
                f"[{symbol}]    Approach: {touch_signal['approach_direction']}"
            )
            self.logger.info(f"[{symbol}] {'=' * 80}")

            return signal

        except Exception as e:
            self.logger.error(
                f"[{symbol}] ❌ Error generating VWAP signal: {e}", exc_info=True
            )
            return None

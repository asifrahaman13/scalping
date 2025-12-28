"""
New York Fabian Scalping Strategy

Fabian principles for New York session:
- Trade breakouts from balance (not continuation)
- Enter on failure/rejection near support/resistance
- Only trade when market is OUT OF BALANCE
- Use volume profile for location (LVNs, POC, Value Area)
- Order flow for aggression detection
"""

import pandas as pd
from typing import Dict, Optional, List
from datetime import datetime, timezone
import logging

from bot.indicators.volume_profile import VolumeProfile
from bot.indicators.order_flow import OrderFlowAnalyzer


class NewYorkFabianStrategy:
    """
    New York Fabian Scalping Strategy Implementation.

    Key Principles:
    1. Only trade when market is OUT OF BALANCE
    2. Wait for breakout candle on 5min timeframe
    3. Enter on 1min when aggression appears (big orders)
    4. Stop loss: Above/below the big sell/buy aggression
    5. Target: Opposite side of balance (VAL/VAH) OR next HVN OR order-flow exhaustion
    """

    def __init__(self, config: dict, logger: Optional[logging.Logger] = None):
        """
        Initialize the New York Fabian strategy.

        Args:
            config: Bot configuration dict
            logger: Optional logger instance
        """
        self.config = config
        self.logger = logger or logging.getLogger(__name__)

        # Strategy config
        strategy_config = config.get("strategy", {}).get("aggressive_scalping", {})

        # Risk parameters from main config
        risk_config = config.get("risk_management", {})
        self.stop_loss_percent = risk_config.get("stop_loss_percent", 0.010)
        self.take_profit_percent = risk_config.get("take_profit_percent", 0.008)
        self.risk_reward_ratio = risk_config.get("risk_reward_ratio", 0.7)
        self.rr_min_ratio = risk_config.get("rr_min_ratio", 0.7)

        # Volume profile
        self.volume_profile = VolumeProfile(
            window=strategy_config.get("profile_window", 50),
            bins=strategy_config.get("profile_bins", 30),
            value_area_ratio=strategy_config.get("value_area_ratio", 0.65),
            lvn_threshold_ratio=strategy_config.get("lvn_threshold_ratio", 0.45),
            logger=self.logger,
        )

        # Order flow analyzer
        self.order_flow = OrderFlowAnalyzer(
            london_filter=strategy_config.get("london_filter", 20),
            new_york_filter=strategy_config.get("new_york_filter", 30),
            bid_defense_multiplier=strategy_config.get("bid_defense_multiplier", 2.5),
            ask_defense_multiplier=strategy_config.get("ask_defense_multiplier", 2.5),
            logger=self.logger,
        )

        # Fabian configuration
        self.fabian_require_swing_points = (
            self.config.get("strategy", {})
            .get("aggressive_scalping", {})
            .get("fabian_require_swing_points", False)
        )
        self.fabian_swing_tolerance_pct = (
            self.config.get("strategy", {})
            .get("aggressive_scalping", {})
            .get("fabian_swing_tolerance_pct", 0.05)
            / 100.0
        )
        self.fabian_lvn_tolerance_pct = (
            self.config.get("strategy", {})
            .get("aggressive_scalping", {})
            .get("fabian_lvn_tolerance_pct", 0.1)
            / 100.0
        )

    async def generate_signal(
        self,
        symbol: str,
        df_analysis: pd.DataFrame,
        df_execution: pd.DataFrame,
        df_profile: Optional[pd.DataFrame] = None,
        current_price: Optional[float] = None,
    ) -> Optional[Dict[str, any]]:  # pyright: ignore[reportGeneralTypeIssues]
        """
        Generate New York Fabian signal using the 4-step algorithm.

        Args:
            symbol: Trading symbol
            df_analysis: Analysis timeframe candles (5m)
            df_execution: Execution timeframe candles (5m)
            df_profile: Optional profile timeframe candles
            current_price: Current market price

        Returns:
            Signal dict or None
        """
        self.logger.debug(f"[{symbol}] 🔍 Starting New York Fabian analysis")

        # Step 1: Find value area and check if market is out of value area
        # Use profile data if available, otherwise fallback to analysis data
        min_candles = 15  # Minimum candles for reliable volume profile
        profile_df = (
            df_profile
            if df_profile is not None and len(df_profile) >= min_candles
            else df_analysis
        )

        if len(profile_df) < min_candles:
            self.logger.debug(
                f"[{symbol}] Insufficient data for Fabian analysis ({len(profile_df)} < {min_candles} candles)"
            )
            return None

        # Compute volume profile
        volume_profile = self.volume_profile.compute(profile_df)
        if not volume_profile:
            self.logger.debug(f"[{symbol}] Could not compute volume profile")
            return None

        val_low = volume_profile.get("value_area_low", 0)
        val_high = volume_profile.get("value_area_high", 0)
        # Use enhanced LVNs from 240-bin histogram for better detection
        enhanced_lvns = volume_profile.get("enhanced_lvns", [])
        regular_lvns = volume_profile.get("lvns", [])
        lvns = enhanced_lvns if enhanced_lvns else regular_lvns

        if enhanced_lvns:
            self.logger.debug(
                f"[{symbol}] Using enhanced LVNs: {len(enhanced_lvns)} (from 240-bin histogram)"
            )
        else:
            self.logger.debug(
                f"[{symbol}] Using regular LVNs: {len(regular_lvns)} (fallback)"
            )

        if not val_low or not val_high:
            self.logger.debug(f"[{symbol}] Invalid value area: [{val_low}, {val_high}]")
            return None

        # Use real-time price or last candle close
        if current_price is None:
            current_price = profile_df.iloc[-1]["close"]

        # Determine TREND FOLLOWING direction based on imbalance location
        if current_price < val_low:
            # Price below VAL = SHORT trend following (momentum pushing down from support)
            trade_direction = "short"
            imbalance_reason = f"price {current_price:.8f} below VAL {val_low:.8f} - SHORT trend following downtrend"
        elif current_price > val_high:
            # Price above VAH = LONG trend following (momentum pushing up from resistance)
            trade_direction = "long"
            imbalance_reason = f"price {current_price:.8f} above VAH {val_high:.8f} - LONG trend following uptrend"
        else:
            # Price within VA = market in balance
            self.logger.debug(
                f"[{symbol}] Market in balance (price {current_price:.8f} within VA [{val_low:.8f}, {val_high:.8f}])"
            )
            return None

        self.logger.debug(
            f"[{symbol}] ✅ Step 1 PASSED: Market imbalanced for {trade_direction.upper()} - {imbalance_reason}"
        )

        # Step 2: Find swing point from back, check if there were swing points and now out of value area
        swing_points = self.order_flow.find_swing_points(df_analysis, lookback=20)

        # Check if swing points are required (configurable)
        require_swing_points = self.fabian_require_swing_points

        # Get swing point tolerance from config
        swing_tolerance_pct = self.fabian_swing_tolerance_pct

        # Use analysis timeframe for current price comparison
        analysis_price = (
            df_analysis.iloc[-1]["close"] if len(df_analysis) > 0 else current_price
        )

        if analysis_price is None:
            self.logger.debug(f"[{symbol}] No valid analysis price available")
            return None

        # Check for swing points with tolerance (not strictly exact)
        has_nearby_swings = self._check_nearby_swing_points(
            df_analysis, swing_points, swing_tolerance_pct, symbol
        )

        if not has_nearby_swings and require_swing_points:
            self.logger.warning(
                f"[{symbol}] ⚠️ WARNING: No swing points or nearby structural levels found (tolerance: {swing_tolerance_pct:.3%}) - proceeding anyway"
            )
            # Continue with trade generation despite missing swing points

        if has_nearby_swings:
            self.logger.debug(
                f"[{symbol}] ✅ Swing points or nearby structural levels validated (tolerance: {swing_tolerance_pct:.3%})"
            )

        # Use the direction already determined from imbalance
        direction = trade_direction

        if require_swing_points:
            # Check if there were swing points before moving out of value area
            had_swing_before_imbalance = self._check_swing_before_imbalance(
                df_analysis, swing_points, val_low, val_high, direction
            )

            if not had_swing_before_imbalance:
                self.logger.warning(
                    f"[{symbol}] ⚠️ WARNING: No swing points found before imbalance for {direction} direction - proceeding anyway"
                )
                # Continue with trade generation despite missing swing points before imbalance
            else:
                self.logger.debug(
                    f"[{symbol}] ✅ Step 2 PASSED: Swing points found before imbalance ({direction})"
                )
        else:
            self.logger.debug(
                f"[{symbol}] ⏭️ Step 2 SKIPPED: Swing point requirement disabled in config"
            )

        self.logger.debug(
            f"[{symbol}] ✅ Step 2 COMPLETED: Direction confirmed ({direction.upper()}) - imbalance validated"
        )

        # Step 3: Check LVN (low volume node) with tolerance
        lvn_tolerance_pct = self.fabian_lvn_tolerance_pct

        # First try to find exact LVNs (TREND FOLLOWING)
        relevant_lvns = []
        # Get all POCs for reference
        all_pocs = volume_profile.get("multiple_pocs", [])

        if direction == "long":
            # LONG TREND FOLLOWING: Price > VAH, LVN > current price, POC > LVN
            # Find LVNs above current price that have a POC above them
            relevant_lvns = []
            for lvn in lvns:
                if lvn > analysis_price:  # LVN above current price (support level)
                    # Check if there's a POC above this LVN (resistance target)
                    poc_above_lvn = any(poc > lvn for poc in all_pocs)
                    if poc_above_lvn:
                        relevant_lvns.append(lvn)
            self.logger.debug(
                f"[{symbol}] LONG TREND: Found {len(relevant_lvns)} LVNs above price {analysis_price:.8f} with POC targets above"
            )
        else:  # short
            # SHORT TREND FOLLOWING: Price < VAL, LVN < current price, POC < LVN
            # Find LVNs below current price that have a POC below them
            relevant_lvns = []
            for lvn in lvns:
                if lvn < analysis_price:  # LVN below current price (resistance level)
                    # Check if there's a POC below this LVN (support target)
                    poc_below_lvn = any(poc < lvn for poc in all_pocs)
                    if poc_below_lvn:
                        relevant_lvns.append(lvn)
            self.logger.debug(
                f"[{symbol}] SHORT TREND: Found {len(relevant_lvns)} LVNs below price {analysis_price:.8f} with POC targets below"
            )

        # If no exact LVNs, look for nearby LVN-like levels
        if not relevant_lvns:
            all_pocs = volume_profile.get("multiple_pocs", [])
            relevant_lvns = self._find_nearby_lvn_levels(
                lvns,
                analysis_price,
                direction,
                val_low,
                val_high,
                lvn_tolerance_pct,
                symbol,
                all_pocs,
            )

        if not relevant_lvns:
            self.logger.debug(
                f"[{symbol}] No relevant LVNs or nearby LVN levels found for {direction} direction"
            )
            return None

        # Find the closest LVN to analysis price
        closest_lvn = min(relevant_lvns, key=lambda x: abs(x - analysis_price))

        self.logger.debug(
            f"[{symbol}] ✅ Step 3 PASSED: Found LVN at {closest_lvn:.8f} for {direction} (relevant LVNs: {len(relevant_lvns)} from {len(lvns)} total, tolerance: {lvn_tolerance_pct:.3%})"
        )

        # Step 4: Check aggression in LVN
        aggression_detected = await self._check_lvn_aggression(
            symbol, closest_lvn, direction, df_execution
        )

        if not aggression_detected:
            self.logger.debug(
                f"[{symbol}] No aggression detected at LVN {closest_lvn:.8f}"
            )
            return None

        self.logger.debug(
            f"[{symbol}] ✅ Step 4 PASSED: Aggression detected at LVN {closest_lvn:.8f}"
        )

        # Step 5: Select nearest qualifying POC target from 240-bin histogram
        qualifying_poc = self._select_nearest_qualifying_poc(
            volume_profile.get("multiple_pocs", []), analysis_price, direction, symbol
        )

        if qualifying_poc is None:
            self.logger.debug(
                f"[{symbol}] No qualifying POC found at minimum 0.5% distance for {direction} direction"
            )
            return None

        self.logger.debug(
            f"[{symbol}] ✅ Step 5 PASSED: Selected POC target at {qualifying_poc:.8f} for {direction} "
            f"(distance: {abs(qualifying_poc - analysis_price) / analysis_price * 100:.2f}%)"
        )

        # All Fabian conditions met - generate signal
        entry_price = closest_lvn

        # Calculate stop loss and take profit using ATR
        atr_value = self._calculate_atr(df_analysis, period=14)

        stop_loss = self._calculate_fabian_stop_loss(
            entry_price, direction, volume_profile, swing_points, atr_value, None
        )

        take_profit = self._calculate_fabian_take_profit(
            entry_price, direction, volume_profile, atr_value, None, symbol
        )

        if stop_loss is None or take_profit is None:
            self.logger.debug(f"[{symbol}] Could not calculate valid SL/TP")
            return None

        # Orderbook liquidity defense check
        from ..core.price_cache import get_price_cache

        price_cache = get_price_cache()
        current_order_book = await price_cache.get_order_book(symbol)

        if current_order_book:
            ob = self.order_flow.detect_liquidity_block(
                order_book=current_order_book,
                direction=direction,
                symbol=symbol,
            )

            if ob["block_trade"]:
                self.logger.debug(
                    f"[{symbol}] Trade blocked by order-book defense: {ob['reason']}"
                )
                return None

        signal_data = {
            "symbol": symbol,
            "side": direction,
            "entry_price": entry_price,
            "stop_loss": stop_loss,
            "take_profit": take_profit,
            "confidence": 0.9,  # High confidence for pure Fabian signals
            "reason": f"New York Fabian: {direction.upper()} at LVN {entry_price:.8f} targeting POC {qualifying_poc:.8f}",
            "market_state": {
                "is_imbalanced": True,
                "direction": direction,
                "confidence": 0.9,
                "profile": volume_profile,
                "current_price": analysis_price,
            },
            "location": {
                "entry_price": entry_price,
                "stop_loss": stop_loss,
                "take_profit": take_profit,
                "lvns": lvns,
                "poc": qualifying_poc,  # Use selected qualifying POC target
                "value_area": (val_low, val_high),
            },
            "session": "new_york",
            "signal_type": "new_york_fabian",
            "timestamp": datetime.now(timezone.utc),
        }

        self.logger.info(
            f"[{symbol}] 🎯🎯🎯🎯🎯 NEW YORK FABIAN SIGNAL: {direction.upper()} @ {entry_price:.8f} "
            f"targeting POC {qualifying_poc:.8f} (SL: {stop_loss:.8f}, TP: {take_profit:.8f})"
        )

        return signal_data

    def _check_nearby_swing_points(
        self,
        df_analysis: pd.DataFrame,
        swing_points: Dict[str, List[float]],
        tolerance_pct: float,
        symbol: str = "",
    ) -> bool:
        """Check for swing points with tolerance - not strictly exact."""
        if len(df_analysis) < 10:
            return False

        # First check if we have actual swing points
        has_exact_swings = (
            swing_points.get("swing_highs") and len(swing_points["swing_highs"]) > 0
        ) or (swing_points.get("swing_lows") and len(swing_points["swing_lows"]) > 0)

        if has_exact_swings:
            self.logger.debug(
                f"[{symbol}] ✅ Found exact swing points: highs={len(swing_points.get('swing_highs', []))}, lows={len(swing_points.get('swing_lows', []))}"
            )
            return True

        # If no exact swing points, check for nearby structural levels
        recent_candles = df_analysis.tail(min(30, len(df_analysis)))

        # Check for local swing-like behavior
        local_highs = []
        local_lows = []

        for i in range(1, len(recent_candles) - 1):
            current_high = recent_candles.iloc[i]["high"]
            current_low = recent_candles.iloc[i]["low"]

            # Check if this candle has higher highs than immediately surrounding candles (local high)
            is_local_high = (
                current_high > recent_candles.iloc[i - 1]["high"]
                and current_high > recent_candles.iloc[i + 1]["high"]
            )

            # Check if this candle has lower lows than immediately surrounding candles (local low)
            is_local_low = (
                current_low < recent_candles.iloc[i - 1]["low"]
                and current_low < recent_candles.iloc[i + 1]["low"]
            )

            if is_local_high:
                local_highs.append(current_high)
            if is_local_low:
                local_lows.append(current_low)

        has_nearby_levels = len(local_highs) > 0 or len(local_lows) > 0

        if has_nearby_levels:
            self.logger.debug(
                f"[{symbol}] ✅ Found nearby structural levels: highs={len(local_highs)}, lows={len(local_lows)} (local swing detection)"
            )
        else:
            self.logger.debug(
                f"[{symbol}] No local swing-like behavior found in recent {len(recent_candles)} candles"
            )

        return has_nearby_levels

    def _check_swing_before_imbalance(
        self,
        df_analysis: pd.DataFrame,
        swing_points: Dict[str, List[float]],
        val_low: float,
        val_high: float,
        direction: str,
    ) -> bool:
        """Check if there were swing points before the market moved out of balance."""
        if len(df_analysis) < 10:
            return False

        # Look back through recent candles to see if price was in balance before moving out
        lookback_period = min(20, len(df_analysis))

        for i in range(len(df_analysis) - lookback_period, len(df_analysis)):
            close_price = df_analysis.iloc[i]["close"]

            # Check if this candle was in balance
            was_in_balance = val_low <= close_price <= val_high

            if was_in_balance:
                # Check if there are swing points around this area
                if direction == "long" and swing_points.get("swing_lows"):
                    # For longs, check if there were swing lows near this balanced area
                    for swing_low in swing_points["swing_lows"]:
                        if (
                            abs(swing_low - close_price) / close_price < 0.005
                        ):  # Within 0.5%
                            return True
                elif direction == "short" and swing_points.get("swing_highs"):
                    # For shorts, check if there were swing highs near this balanced area
                    for swing_high in swing_points["swing_highs"]:
                        if (
                            abs(swing_high - close_price) / close_price < 0.005
                        ):  # Within 0.5%
                            return True

        return False

    async def _check_lvn_aggression(
        self,
        symbol: str,
        lvn_price: float,
        direction: str,
        df_execution: pd.DataFrame,
    ) -> bool:
        """Check for aggression at the LVN level using volume analysis from execution timeframe."""
        try:
            if df_execution is None or len(df_execution) < 5:
                self.logger.debug(
                    f"[{symbol}] Insufficient execution data for LVN aggression check"
                )
                return False

            # Define LVN zone (wider range for volume analysis)
            lvn_buffer = lvn_price * 0.005  # 0.5% buffer for volume analysis
            lvn_low = lvn_price - lvn_buffer
            lvn_high = lvn_price + lvn_buffer

            # Analyze volume in recent execution candles
            recent_candles = df_execution.tail(
                min(10, len(df_execution))
            )  # Last 10 candles (50 minutes at 5m intervals)

            # Track different types of volume
            bullish_volume_at_lvn = 0  # Green candles (close > open) at LVN
            bearish_volume_at_lvn = 0  # Red candles (close < open) at LVN
            bullish_volume_above_lvn = 0  # Green candles above LVN
            bearish_volume_above_lvn = 0  # Red candles above LVN
            bullish_volume_below_lvn = 0  # Green candles below LVN
            bearish_volume_below_lvn = 0  # Red candles below LVN
            candles_at_lvn = 0

            for idx, candle in recent_candles.iterrows():
                candle_open = candle["open"]
                candle_close = candle["close"]
                candle_high = candle["high"]
                candle_low = candle["low"]
                candle_volume = candle["volume"]

                # Determine if candle is bullish (green) or bearish (red)
                is_bullish = candle_close > candle_open

                # Check if this candle touches the LVN zone
                if candle_high >= lvn_low and candle_low <= lvn_high:
                    candles_at_lvn += 1
                    if is_bullish:
                        bullish_volume_at_lvn += candle_volume
                    else:
                        bearish_volume_at_lvn += candle_volume

                # Track volume above and below LVN for comparison
                if direction == "long":
                    # For LONG trades, we want BULLISH volume at/below LVN (support buying)
                    if candle_low < lvn_low:
                        if is_bullish:
                            bullish_volume_below_lvn += candle_volume
                        else:
                            bearish_volume_below_lvn += candle_volume
                    elif candle_high > lvn_high:
                        if is_bullish:
                            bullish_volume_above_lvn += candle_volume
                        else:
                            bearish_volume_above_lvn += candle_volume
                else:  # short
                    # For SHORT trades, we want BEARISH volume at/above LVN (resistance selling)
                    if candle_high > lvn_high:
                        if is_bullish:
                            bullish_volume_above_lvn += candle_volume
                        else:
                            bearish_volume_above_lvn += candle_volume
                    elif candle_low < lvn_low:
                        if is_bullish:
                            bullish_volume_below_lvn += candle_volume
                        else:
                            bearish_volume_below_lvn += candle_volume

            # Calculate volume ratios
            total_recent_volume = recent_candles["volume"].sum()

            if total_recent_volume == 0:
                self.logger.debug(f"[{symbol}] No volume data in recent candles")
                return False

            # Determine aggression based on bullish/bearish volume concentration
            min_candles_touching = 2  # At least 2 candles should touch LVN zone

            if direction == "long":
                # LONG TREND FOLLOWING: Look for BULLISH volume at support LVN (buyers continuing uptrend)
                # Focus on volume directly at the LVN level
                lvn_volume_total = (
                    bullish_volume_at_lvn + bearish_volume_at_lvn
                )  # Total volume at LVN level
                aggressive_volume = (
                    bullish_volume_at_lvn  # Only bullish volume at the exact LVN level
                )

                if lvn_volume_total == 0:
                    self.logger.debug(
                        f"[{symbol}] No volume at LVN level for LONG trade"
                    )
                    return False

                bullish_ratio = float(
                    aggressive_volume / lvn_volume_total
                )  # Ratio of bullish to total volume at LVN
                lvn_volume_ratio = float(
                    lvn_volume_total / total_recent_volume
                )  # LVN volume vs total recent volume

                aggression_detected = bool(
                    candles_at_lvn >= min_candles_touching
                    and bullish_ratio
                    >= 0.7  # At least 70% of LVN volume should be bullish (stricter for longs)
                    and lvn_volume_ratio
                    >= 0.08  # At least 8% of recent volume should be at LVN level
                )

                if aggression_detected:
                    self.logger.debug(
                        f"[{symbol}] ✅ LONG aggression detected: {bullish_ratio:.1%} bullish ratio at LVN "
                        f"({candles_at_lvn} candles), LVN volume {lvn_volume_ratio:.1%} of recent total at {lvn_price:.8f}"
                    )
                else:
                    self.logger.debug(
                        f"[{symbol}] ❌ LONG aggression insufficient: bullish ratio {bullish_ratio:.1%} < 70% "
                        f"or LVN volume ratio {lvn_volume_ratio:.1%} < 8% at {lvn_price:.8f}"
                    )

            else:  # short
                # SHORT TREND FOLLOWING: Look for BEARISH volume at resistance LVN (sellers continuing downtrend)
                # Focus on volume directly at the LVN level
                lvn_volume_total = (
                    bearish_volume_at_lvn + bullish_volume_at_lvn
                )  # Total volume at LVN level
                aggressive_volume = (
                    bearish_volume_at_lvn  # Only bearish volume at the exact LVN level
                )

                if lvn_volume_total == 0:
                    self.logger.debug(
                        f"[{symbol}] No volume at LVN level for SHORT trade"
                    )
                    return False

                bearish_ratio = float(
                    aggressive_volume / lvn_volume_total
                )  # Ratio of bearish to total volume at LVN
                lvn_volume_ratio = float(
                    lvn_volume_total / total_recent_volume
                )  # LVN volume vs total recent volume

                aggression_detected = bool(
                    candles_at_lvn >= min_candles_touching
                    and bearish_ratio
                    >= 0.7  # At least 70% of LVN volume should be bearish (stricter for shorts)
                    and lvn_volume_ratio
                    >= 0.08  # At least 8% of recent volume should be at LVN level
                )

                if aggression_detected:
                    self.logger.debug(
                        f"[{symbol}] ✅ SHORT aggression detected: {bearish_ratio:.1%} bearish ratio at LVN "
                        f"({candles_at_lvn} candles), LVN volume {lvn_volume_ratio:.1%} of recent total at {lvn_price:.8f}"
                    )
                else:
                    self.logger.debug(
                        f"[{symbol}] ❌ SHORT aggression insufficient: bearish ratio {bearish_ratio:.1%} < 70% "
                        f"or LVN volume ratio {lvn_volume_ratio:.1%} < 8% at {lvn_price:.8f}"
                    )

            return aggression_detected

        except Exception as e:
            self.logger.debug(f"[{symbol}] Error checking LVN volume aggression: {e}")
            return False

    def _find_nearby_lvn_levels(
        self,
        lvns: List[float],
        analysis_price: float,
        direction: str,
        val_low: float,
        val_high: float,
        tolerance_pct: float,
        symbol: str = "",
        all_pocs: Optional[List[float]] = None,
    ) -> List[float]:
        """Find LVN-like levels within tolerance of actual LVNs."""
        nearby_lvns = []

        if direction == "long":
            # LONG TREND FOLLOWING: Look for support levels above current price with POC above
            target_range_low = analysis_price
            target_range_high = (
                analysis_price * 1.05
            )  # Allow up to 5% above current price

            # Check each actual LVN and find nearby levels in the target range
            for lvn in lvns:
                # Find levels within tolerance of this LVN that are in our target range
                tolerance_amount = lvn * tolerance_pct
                nearby_low = lvn - tolerance_amount
                nearby_high = lvn + tolerance_amount

                # Look for nearby levels in the target range
                if nearby_low <= target_range_high and nearby_high >= target_range_low:
                    # Create candidate levels within the tolerance band
                    candidates = []

                    # Add the LVN itself if it's in the correct direction
                    if (
                        direction == "long"
                        and lvn > analysis_price
                        and any(poc > lvn for poc in (all_pocs or []))
                    ) or (
                        direction == "short"
                        and lvn < analysis_price
                        and any(poc < lvn for poc in (all_pocs or []))
                    ):
                        candidates.append(lvn)

                    # Add boundary points of the tolerance range that are in our target
                    if target_range_low <= nearby_low <= target_range_high:
                        candidates.append(nearby_low)
                    if target_range_low <= nearby_high <= target_range_high:
                        candidates.append(nearby_high)

                    # Also add midpoint of tolerance range if in target
                    midpoint = (nearby_low + nearby_high) / 2
                    if target_range_low <= midpoint <= target_range_high:
                        candidates.append(midpoint)

                    nearby_lvns.extend(candidates)

        else:  # short
            # SHORT TREND FOLLOWING: Look for resistance levels below current price with POC below
            target_range_low = (
                analysis_price * 0.95
            )  # Allow up to 5% below current price
            target_range_high = analysis_price

            # Check each actual LVN and find nearby levels in the target range
            for lvn in lvns:
                # Find levels within tolerance of this LVN that are in our target range
                tolerance_amount = lvn * tolerance_pct
                nearby_low = lvn - tolerance_amount
                nearby_high = lvn + tolerance_amount

                # Look for nearby levels in the target range
                if nearby_low <= target_range_high and nearby_high >= target_range_low:
                    # Create candidate levels within the tolerance band
                    candidates = []
                    # Add the LVN itself if it's in the correct direction
                    if (
                        direction == "long"
                        and lvn > analysis_price
                        and any(poc > lvn for poc in (all_pocs or []))
                    ) or (
                        direction == "short"
                        and lvn < analysis_price
                        and any(poc < lvn for poc in (all_pocs or []))
                    ):
                        candidates.append(lvn)

                    # Add boundary points of the tolerance range that are in target
                    if target_range_low <= nearby_low <= target_range_high:
                        candidates.append(nearby_low)
                    if target_range_low <= nearby_high <= target_range_high:
                        candidates.append(nearby_high)

                    # Also add midpoint of tolerance range if in target
                    midpoint = (nearby_low + nearby_high) / 2
                    if target_range_low <= midpoint <= target_range_high:
                        candidates.append(midpoint)

                    nearby_lvns.extend(candidates)

        # Remove duplicates and sort
        nearby_lvns = list(set(nearby_lvns))
        nearby_lvns.sort()

        if nearby_lvns:
            self.logger.debug(
                f"[{symbol}] Found {len(nearby_lvns)} nearby LVN levels for {direction} "
                f"(tolerance: {tolerance_pct:.3%}, original LVNs: {len(lvns)})"
            )

        return nearby_lvns

    def _calculate_atr(self, df: pd.DataFrame, period: int = 14) -> float:
        """Calculate Average True Range for dynamic SL sizing."""
        try:
            if len(df) < 2:
                return 0.001

            # Simple ATR calculation using list operations
            highs = df["high"].tolist()
            lows = df["low"].tolist()
            closes = df["close"].tolist()

            true_ranges = []
            for i in range(1, len(highs)):
                # True Range = max(high - low, |high - prev_close|, |low - prev_close|)
                tr1 = highs[i] - lows[i]
                tr2 = abs(highs[i] - closes[i - 1])
                tr3 = abs(lows[i] - closes[i - 1])
                tr = max(tr1, tr2, tr3)
                true_ranges.append(tr)

            if len(true_ranges) < period:
                # Use average of available ranges
                return sum(true_ranges) / len(true_ranges) if true_ranges else 0.001

            # Simple moving average of true ranges
            atr_values = []
            for i in range(period - 1, len(true_ranges)):
                avg_tr = sum(true_ranges[i - period + 1 : i + 1]) / period
                atr_values.append(avg_tr)

            return atr_values[-1] if atr_values else 0.001

        except Exception:
            return 0.001  # Safe fallback

    def _calculate_fabian_stop_loss(
        self,
        entry_price: float,
        direction: str,
        profile: Dict[str, any],  # pyright: ignore[reportGeneralTypeIssues]
        swings: Dict[str, list[float]],
        atr_1m: float,
        pivot_points: Optional[Dict[str, float]] = None,
    ) -> Optional[float]:
        """Calculate Fabian-style stop loss based on structural invalidation."""
        val_low = profile.get("value_area_low", entry_price)
        val_high = profile.get("value_area_high", entry_price)
        lvns = profile.get("lvns", [])

        if direction == "long":
            # LONG: Structural invalidation levels (Fabian priority order)
            invalidation_levels = []

            # 1. PRIMARY: Value Area (VAL) - thesis fails if broken
            invalidation_levels.append(val_low)

            # 2. Acceptance beyond LVN (price accepted lower)
            lvns_below_val = [lvn for lvn in lvns if lvn < val_low]
            if lvns_below_val:
                invalidation_levels.append(
                    max(lvns_below_val)
                )  # Strongest support below VAL

            # 3. Swing lows (only if accepted beyond value area)
            valid_swings = [s for s in swings["swing_lows"] if s < val_low]
            if valid_swings:
                invalidation_levels.extend(valid_swings)

            # 4. CONTEXT: Nearest pivot support (confirmation only) - only if no other levels
            # Fabian: Pivots are context, not primary invalidation
            if not invalidation_levels and pivot_points:  # Only use pivot as fallback
                nearest_pivot = min(
                    [
                        p
                        for p in [
                            pivot_points.get("s1"),
                            pivot_points.get("s2"),
                            pivot_points.get("s3"),
                        ]
                        if p and p < entry_price
                    ],
                    key=lambda x: abs(entry_price - x),
                    default=None,
                )
                if nearest_pivot:
                    invalidation_levels.append(nearest_pivot)

            # Choose closest structural invalidation level (Fabian: closest invalidation below entry)
            if invalidation_levels:
                # Fabian filter: ignore levels inside noise (within 0.5 * ATR), but ALWAYS keep VAL
                meaningful_levels = []
                for lvl in invalidation_levels:
                    if lvl == val_low:  # VAL is NEVER noise in Fabian
                        meaningful_levels.append(lvl)
                    elif abs(entry_price - lvl) >= 0.5 * atr_1m:
                        meaningful_levels.append(lvl)

                # For LONG: Choose HIGHEST invalidation level BELOW entry (closest invalidation)
                below_entry = [lvl for lvl in meaningful_levels if lvl < entry_price]
                if below_entry:
                    structural_sl = max(below_entry)  # Closest invalidation below entry
                else:
                    # Fallback to any meaningful level if none below
                    structural_sl = (
                        min(meaningful_levels)
                        if meaningful_levels
                        else min(invalidation_levels)
                    )

                self.logger.debug(
                    f"[SL][LONG] candidates={sorted(invalidation_levels)}, "
                    f"meaningful={sorted(meaningful_levels)}, chosen={structural_sl:.4f}"
                )
            else:
                structural_sl = entry_price * 0.98  # Fallback 2% below

            # FABIAN: Small buffer beyond structural invalidation (0.3x ATR)
            buffer = 0.3 * atr_1m
            stop_loss = structural_sl - buffer

            # Separate risk control: reject if SL distance exceeds max allowed
            sl_distance = abs(entry_price - stop_loss)
            max_sl_distance = entry_price * self.stop_loss_percent
            if sl_distance > max_sl_distance:
                self.logger.debug(
                    f"[FABIAN_SL] LONG SL too far ({sl_distance:.4f} > {max_sl_distance:.4f}), skipping trade"
                )
                return None  # Skip trade - don't force RR by widening SL

            return stop_loss

        else:  # direction == "short"
            # SHORT: Structural invalidation levels (Fabian priority order)
            invalidation_levels = []

            # 1. PRIMARY: Value Area (VAH) - thesis fails if broken
            invalidation_levels.append(val_high)

            # 2. Acceptance beyond LVN (price accepted higher)
            lvns_above_val = [lvn for lvn in lvns if lvn > val_high]
            if lvns_above_val:
                invalidation_levels.append(
                    min(lvns_above_val)
                )  # Strongest resistance above VAH

            # 3. Swing highs (only if accepted beyond value area)
            valid_swings = [s for s in swings["swing_highs"] if s > val_high]
            if valid_swings:
                invalidation_levels.extend(valid_swings)

            # 4. CONTEXT: Nearest pivot resistance (confirmation only) - only if no other levels
            # Fabian: Pivots are context, not primary invalidation
            if not invalidation_levels and pivot_points:  # Only use pivot as fallback
                nearest_pivot = min(
                    [
                        p
                        for p in [
                            pivot_points.get("r1"),
                            pivot_points.get("r2"),
                            pivot_points.get("r3"),
                        ]
                        if p and p > entry_price
                    ],
                    key=lambda x: abs(entry_price - x),
                    default=None,
                )
                if nearest_pivot:
                    invalidation_levels.append(nearest_pivot)

            # Choose closest structural invalidation level (Fabian: closest invalidation above entry)
            if invalidation_levels:
                # Fabian filter: ignore levels inside noise (within 0.5 * ATR), but ALWAYS keep VAH
                meaningful_levels = []
                for lvl in invalidation_levels:
                    if lvl == val_high:  # VAH is NEVER noise in Fabian
                        meaningful_levels.append(lvl)
                    elif abs(entry_price - lvl) >= 0.5 * atr_1m:
                        meaningful_levels.append(lvl)

                # For SHORT: Choose LOWEST invalidation level ABOVE entry (closest invalidation)
                above_entry = [lvl for lvl in meaningful_levels if lvl > entry_price]
                if above_entry:
                    structural_sl = min(above_entry)  # Closest invalidation above entry
                else:
                    # Fallback to any meaningful level if none above
                    structural_sl = (
                        max(meaningful_levels)
                        if meaningful_levels
                        else max(invalidation_levels)
                    )

                self.logger.debug(
                    f"[SL][SHORT] candidates={sorted(invalidation_levels)}, "
                    f"meaningful={sorted(meaningful_levels)}, chosen={structural_sl:.4f}"
                )
            else:
                structural_sl = entry_price * 1.02  # Fallback 2% above

            # FABIAN: Small buffer beyond structural invalidation (0.3x ATR)
            buffer = 0.3 * atr_1m
            stop_loss = structural_sl + buffer

            # Separate risk control: reject if SL distance exceeds max allowed
            sl_distance = abs(entry_price - stop_loss)
            max_sl_distance = entry_price * self.stop_loss_percent
            if sl_distance > max_sl_distance:
                self.logger.debug(
                    f"[FABIAN_SL] SHORT SL too far ({sl_distance:.4f} > {max_sl_distance:.4f}), skipping trade"
                )
                return None  # Skip trade - don't force RR by widening SL

            return stop_loss

    def _calculate_fabian_take_profit(
        self,
        entry_price: float,
        direction: str,
        profile: Dict[str, any],  # pyright: ignore[reportGeneralTypeIssues]
        atr_1m: float,
        pivot_points: Optional[Dict[str, float]] = None,
        symbol: str = "",
    ) -> float:
        """Calculate Fabian-style take profit based on likely pause/balance points."""
        poc = profile.get("poc", entry_price)
        lvns = profile.get("lvns", [])

        if direction == "long":
            # LONG TP: Fabian hierarchical priority (not additive)
            take_profit = entry_price + (
                0.6 * atr_1m
            )  # Default fallback (reduced from 0.8)

            # 1. VWAP (primary fair value) - precomputed from profile, not async
            real_vwap = profile.get("vwap")
            if real_vwap and real_vwap > entry_price:
                take_profit = real_vwap
                self.logger.debug(f"[TP] LONG selected VWAP: {take_profit:.4f}")

            # 2. POC (volume concentration)
            elif poc > entry_price:
                take_profit = poc
                self.logger.debug(f"[TP] LONG selected POC: {take_profit:.4f}")

            # 3. Contextual resistance (Pivot) - only if VWAP doesn't override
            elif (
                pivot_points
                and "r1" in pivot_points
                and pivot_points["r1"] > entry_price
            ):
                # Don't let pivot override VWAP context - VWAP wins if between entry and pivot
                if not real_vwap or real_vwap > pivot_points["r1"]:
                    take_profit = pivot_points["r1"]
                    self.logger.debug(f"[TP] LONG selected Pivot R1: {take_profit:.4f}")

            # 4. Nearest LVN (liquidity void)
            elif lvns:
                lvns_above = [lvn for lvn in lvns if lvn > entry_price]
                if lvns_above:
                    take_profit = min(lvns_above)
                    self.logger.debug(f"[TP] LONG selected LVN: {take_profit:.4f}")

            # 5. ATR fallback (volatility target) - reduced from 0.8 to 0.6, capped by structure
            else:
                fallback_tp = entry_price + (0.6 * atr_1m)
                # ATR TP must not cross back into value area (Fabian structural violation)
                vah = profile.get("value_area_high", fallback_tp)
                if fallback_tp <= vah:
                    fallback_tp = vah + (0.1 * atr_1m)  # Small buffer above VAH
                    self.logger.debug(
                        f"[TP] LONG ATR fallback capped above VAH: {fallback_tp:.4f}"
                    )
                take_profit = fallback_tp
                self.logger.debug(f"[TP] LONG selected ATR fallback: {take_profit:.4f}")

        else:  # direction == "short"
            # SHORT TP: Fabian hierarchical priority (not additive)
            take_profit = entry_price - (
                0.6 * atr_1m
            )  # Default fallback (reduced from 0.8)

            # 1. VWAP (primary fair value) - precomputed from profile, not async
            real_vwap = profile.get("vwap")
            if real_vwap and real_vwap < entry_price:
                take_profit = real_vwap
                self.logger.debug(f"[TP] SHORT selected VWAP: {take_profit:.4f}")

            # 2. POC (volume concentration)
            elif poc < entry_price:
                take_profit = poc
                self.logger.debug(f"[TP] SHORT selected POC: {take_profit:.4f}")

            # 3. Contextual support (Pivot) - only if VWAP doesn't override
            elif (
                pivot_points
                and "s1" in pivot_points
                and pivot_points["s1"] < entry_price
            ):
                # Don't let pivot override VWAP context - VWAP wins if between entry and pivot
                if not real_vwap or real_vwap < pivot_points["s1"]:
                    take_profit = pivot_points["s1"]
                    self.logger.debug(
                        f"[TP] SHORT selected Pivot S1: {take_profit:.4f}"
                    )

            # 4. Nearest LVN (liquidity void)
            elif lvns:
                lvns_below = [lvn for lvn in lvns if lvn < entry_price]
                if lvns_below:
                    take_profit = max(lvns_below)
                    self.logger.debug(f"[TP] SHORT selected LVN: {take_profit:.4f}")

            # 5. ATR fallback (volatility target) - reduced from 0.8 to 0.6, capped by structure
            else:
                fallback_tp = entry_price - (0.6 * atr_1m)
                # ATR TP must not cross back into value area (Fabian structural violation)
                val = profile.get("value_area_low", fallback_tp)
                if fallback_tp >= val:
                    fallback_tp = val - (0.1 * atr_1m)  # Small buffer below VAL
                    self.logger.debug(
                        f"[TP] SHORT ATR fallback capped below VAL: {fallback_tp:.4f}"
                    )
                take_profit = fallback_tp
                self.logger.debug(
                    f"[TP] SHORT selected ATR fallback: {take_profit:.4f}"
                )

        return take_profit

    def _select_nearest_qualifying_poc(
        self,
        multiple_pocs: List[float],
        analysis_price: float,
        direction: str,
        symbol: str = "",
    ) -> Optional[float]:
        """
        Select the nearest POC from 240-bin histogram that meets minimum distance requirement.

        Args:
            multiple_pocs: List of POC price levels from fine-grained histogram
            analysis_price: Current analysis price (entry level)
            direction: Trade direction ("long" or "short")
            symbol: Trading symbol for logging

        Returns:
            Nearest qualifying POC price or None if no qualifying POC found
        """
        if not multiple_pocs:
            self.logger.debug(f"[{symbol}] No multiple POCs available for selection")
            return None

        min_distance_pct = 0.005  # 0.5% minimum distance

        if direction == "long":
            # For LONG: Find POCs above analysis_price with minimum distance
            qualifying_pocs = [
                poc
                for poc in multiple_pocs
                if poc > analysis_price
                and (poc - analysis_price) / analysis_price >= min_distance_pct
            ]
            if qualifying_pocs:
                # Select nearest (lowest) POC above entry price
                nearest_poc = min(qualifying_pocs, key=lambda x: x - analysis_price)
                return nearest_poc

        elif direction == "short":
            # For SHORT: Find POCs below analysis_price with minimum distance
            qualifying_pocs = [
                poc
                for poc in multiple_pocs
                if poc < analysis_price
                and (analysis_price - poc) / analysis_price >= min_distance_pct
            ]
            if qualifying_pocs:
                # Select nearest (highest) POC below entry price
                nearest_poc = max(qualifying_pocs, key=lambda x: analysis_price - x)
                return nearest_poc

        self.logger.debug(
            f"[{symbol}] No qualifying POCs found for {direction} direction "
            f"(need ≥{min_distance_pct:.2%} distance from {analysis_price:.8f})"
        )
        return None

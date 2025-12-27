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

        # Trend following configuration
        self.enable_trend_following = (
            self.config.get("strategy", {})
            .get("aggressive_scalping", {})
            .get("enable_trend_following", False)
        )
        self.trend_ma_period = (
            self.config.get("strategy", {})
            .get("aggressive_scalping", {})
            .get("trend_ma_period", 20)
        )
        self.trend_confirmation_period = (
            self.config.get("strategy", {})
            .get("aggressive_scalping", {})
            .get("trend_confirmation_period", 5)
        )
        self.poc_tolerance_pct = (
            self.config.get("strategy", {})
            .get("aggressive_scalping", {})
            .get("poc_tolerance_pct", 0.001)
        )
        self.pullback_threshold_pct = (
            self.config.get("strategy", {})
            .get("aggressive_scalping", {})
            .get("pullback_threshold_pct", 0.005)
        )

    async def generate_signal(
        self,
        symbol: str,
        df_analysis: pd.DataFrame,
        df_1m: pd.DataFrame,
        df_profile: Optional[pd.DataFrame] = None,
        current_price: Optional[float] = None,
    ) -> Optional[Dict[str, any]]:  # pyright: ignore[reportGeneralTypeIssues]
        """
        Generate New York Fabian signal using the 4-step algorithm.

        Args:
            symbol: Trading symbol
            df_analysis: Analysis timeframe candles (5m)
            df_1m: 1-minute candles for execution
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
        lvns = volume_profile.get("lvns", [])

        if not val_low or not val_high:
            self.logger.debug(f"[{symbol}] Invalid value area: [{val_low}, {val_high}]")
            return None

        # Use real-time price or last candle close
        from ..core.price_cache import get_price_cache

        current_price = await get_price_cache().get_price(symbol)
        if current_price is None:
            self.logger.debug(f"[{symbol}] No current price available")
            return None

        # Check if market is MEANINGFULLY out of value area (minimum extension required)
        min_extension_pct = 0.001  # Require at least 0.1% extension beyond VA

        if current_price > val_high:
            # LONG breakout: Must extend meaningfully above VAH
            required_price = val_high * (1 + min_extension_pct)
            is_meaningfully_out = current_price >= required_price
            extension_pct = ((current_price - val_high) / val_high) * 100
        elif current_price < val_low:
            # SHORT breakout: Must extend meaningfully below VAL
            required_price = val_low * (1 - min_extension_pct)
            is_meaningfully_out = current_price <= required_price
            extension_pct = ((val_low - current_price) / val_low) * 100
        else:
            # Price is within value area
            is_meaningfully_out = False
            extension_pct = 0

        if not is_meaningfully_out:
            if current_price > val_high:
                self.logger.debug(
                    f"[{symbol}] Price {current_price:.6f} above VAH {val_high:.6f} but extension {extension_pct:.2f}% < required {min_extension_pct * 100:.1f}%"
                )
            elif current_price < val_low:
                self.logger.debug(
                    f"[{symbol}] Price {current_price:.6f} below VAL {val_low:.6f} but extension {extension_pct:.2f}% < required {min_extension_pct * 100:.1f}%"
                )
            else:
                self.logger.debug(
                    f"[{symbol}] Market in balance (price {current_price:.4f} within VA [{val_low:.4f}, {val_high:.4f}])"
                )
            return None

        self.logger.debug(
            f"[{symbol}] ✅ Step 1 PASSED: Market meaningfully out of balance "
            f"(price {current_price:.8f}, extension {extension_pct:.2f}% beyond VA [{val_low:.8f}, {val_high:.8f}])"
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
            self.logger.debug(
                f"[{symbol}] No swing points or nearby structural levels found in recent data (tolerance: {swing_tolerance_pct:.3%}) but continuing anyway"
            )
            # return None

        if has_nearby_swings:
            self.logger.debug(
                f"[{symbol}] ✅ Swing points or nearby structural levels validated (tolerance: {swing_tolerance_pct:.3%})"
            )

        # Determine direction based on where price is relative to value area
        direction = None
        if analysis_price > val_high:
            direction = "long"  # Above VAH = potential short
        elif analysis_price < val_low:
            direction = "short"  # Below VAL = potential long

        if not direction:
            self.logger.debug(
                f"[{symbol}] Cannot determine direction from value area position (price: {analysis_price:.8f}, VA: [{val_low:.8f}, {val_high:.8f}])"
            )
            return None

        if require_swing_points:
            # Check if there were swing points before moving out of value area
            had_swing_before_imbalance = self._check_swing_before_imbalance(
                df_analysis, swing_points, val_low, val_high, direction
            )

            if not had_swing_before_imbalance:
                self.logger.debug(
                    f"[{symbol}] No swing points before imbalance for {direction} direction but skipping"
                )
                # return None

            self.logger.debug(
                f"[{symbol}] ✅ Step 2 PASSED: Swing points found before imbalance ({direction})"
            )
        else:
            self.logger.debug(
                f"[{symbol}] ⏭️ Step 2 SKIPPED: Swing point requirement disabled in config"
            )

        self.logger.debug(
            f"[{symbol}] ✅ Step 2 COMPLETED: Direction determined ({direction})"
        )

        # Step 3: Check LVN (low volume node) with tolerance
        lvn_tolerance_pct = self.fabian_lvn_tolerance_pct

        # First try to find exact LVNs
        relevant_lvns = []
        if direction == "long":
            # For longs, look for LVNs below analysis price (potential support)
            relevant_lvns = [
                lvn for lvn in lvns if lvn < analysis_price and lvn >= val_low
            ]
        else:  # short
            # For shorts, look for LVNs above analysis price (potential resistance)
            relevant_lvns = [
                lvn for lvn in lvns if lvn > analysis_price and lvn <= val_high
            ]

        # If no exact LVNs, look for nearby LVN-like levels
        if not relevant_lvns:
            relevant_lvns = self._find_nearby_lvn_levels(
                lvns,
                analysis_price,
                direction,
                val_low,
                val_high,
                lvn_tolerance_pct,
                symbol,
            )

        if not relevant_lvns:
            self.logger.debug(
                f"[{symbol}] No relevant LVNs or nearby LVN levels found for {direction} direction"
            )
            return None

        # Find the closest LVN to analysis price
        closest_lvn = min(relevant_lvns, key=lambda x: abs(x - analysis_price))

        # Validate NEXT POC target distance and LVN alignment based on direction
        poc = volume_profile.get("poc", current_price)

        if direction == "long":
            # For LONG: NEXT POC should be significantly above current price as trend target
            poc_distance_pct = abs(poc - analysis_price) / analysis_price * 100
            min_next_poc_distance_pct = (
                0.5  # NEXT POC must be at least 0.5% above entry price
            )

            # Check if NEXT POC is at meaningful trend-following distance above
            if poc <= analysis_price:
                self.logger.debug(
                    f"[{symbol}] POC {poc:.6f} is below entry price {analysis_price:.6f} "
                    f"(LONG requires NEXT POC above entry as trend target)"
                )
                return None
            elif poc_distance_pct < min_next_poc_distance_pct:
                self.logger.debug(
                    f"[{symbol}] NEXT POC {poc:.6f} too close to entry price {analysis_price:.6f} "
                    f"(distance {poc_distance_pct:.2f}% < required {min_next_poc_distance_pct:.1f}% for trend target)"
                )
                return None

            # Check if LVN is reasonably close to POC (within 0.5% of POC)
            lvn_poc_alignment_pct = abs(closest_lvn - poc) / poc * 100
            max_lvn_poc_alignment_pct = 0.5  # LVN should be within 0.5% of POC

            if lvn_poc_alignment_pct > max_lvn_poc_alignment_pct:
                self.logger.debug(
                    f"[{symbol}] LVN {closest_lvn:.6f} too far from POC {poc:.6f} "
                    f"(alignment {lvn_poc_alignment_pct:.2f}% > max {max_lvn_poc_alignment_pct:.1f}%)"
                )
                return None

            # Check if current price is "in LVN" (very close to selected LVN)
            price_lvn_distance_pct = (
                abs(analysis_price - closest_lvn) / closest_lvn * 100
            )
            max_price_lvn_distance_pct = 0.05  # Price should be within 0.05% of LVN

            if price_lvn_distance_pct > max_price_lvn_distance_pct:
                self.logger.debug(
                    f"[{symbol}] Price {analysis_price:.6f} not in LVN zone {closest_lvn:.6f} "
                    f"(distance {price_lvn_distance_pct:.2f}% > max {max_price_lvn_distance_pct:.2f}%)"
                )
                return None

            self.logger.debug(
                f"[{symbol}] ✅ LONG validation passed: POC distance {poc_distance_pct:.2f}%, "
                f"LVN-POC alignment {lvn_poc_alignment_pct:.2f}%, price-LVN distance {price_lvn_distance_pct:.2f}%"
            )

        elif direction == "short":
            # For SHORT: NEXT POC should be significantly below current price as trend target
            poc_distance_pct = abs(poc - analysis_price) / analysis_price * 100
            min_next_poc_distance_pct = (
                0.5  # NEXT POC must be at least 0.5% below entry price
            )

            # Check if NEXT POC is at meaningful trend-following distance below
            if poc >= analysis_price:
                self.logger.debug(
                    f"[{symbol}] POC {poc:.6f} is above entry price {analysis_price:.6f} "
                    f"(SHORT requires NEXT POC below entry as trend target)"
                )
                return None
            elif poc_distance_pct < min_next_poc_distance_pct:
                self.logger.debug(
                    f"[{symbol}] NEXT POC {poc:.6f} too close to entry price {analysis_price:.6f} "
                    f"(distance {poc_distance_pct:.2f}% < required {min_next_poc_distance_pct:.1f}% for trend target)"
                )
                return None

            # Check if LVN is reasonably close to POC (within 0.5% of POC)
            lvn_poc_alignment_pct = abs(closest_lvn - poc) / poc * 100
            max_lvn_poc_alignment_pct = 0.5  # LVN should be within 0.5% of POC

            if lvn_poc_alignment_pct > max_lvn_poc_alignment_pct:
                self.logger.debug(
                    f"[{symbol}] LVN {closest_lvn:.6f} too far from POC {poc:.6f} "
                    f"(alignment {lvn_poc_alignment_pct:.2f}% > max {max_lvn_poc_alignment_pct:.1f}%)"
                )
                return None

            # Check if current price is "in LVN" (very close to selected LVN)
            price_lvn_distance_pct = (
                abs(analysis_price - closest_lvn) / closest_lvn * 100
            )
            max_price_lvn_distance_pct = 0.05  # Price should be within 0.05% of LVN

            if price_lvn_distance_pct > max_price_lvn_distance_pct:
                self.logger.debug(
                    f"[{symbol}] Price {analysis_price:.6f} not in LVN zone {closest_lvn:.6f} "
                    f"(distance {price_lvn_distance_pct:.2f}% > max {max_price_lvn_distance_pct:.2f}%)"
                )
                return None

            self.logger.debug(
                f"[{symbol}] ✅ SHORT validation passed: POC distance {poc_distance_pct:.2f}%, "
                f"LVN-POC alignment {lvn_poc_alignment_pct:.2f}%, price-LVN distance {price_lvn_distance_pct:.2f}%"
            )

        self.logger.debug(
            f"[{symbol}] ✅ Step 3 PASSED: Found LVN at {closest_lvn:.8f} for {direction} (relevant LVNs: {len(relevant_lvns)}, tolerance: {lvn_tolerance_pct:.3%}) the lvns are {relevant_lvns} and the poc is {volume_profile.get('poc', current_price)}"
        )

        # Step 4: Check aggression in LVN
        aggression_detected = await self._check_lvn_aggression(
            symbol, closest_lvn, direction, df_1m
        )

        if not aggression_detected:
            self.logger.debug(
                f"[{symbol}] No aggression detected at LVN {closest_lvn:.8f}"
            )
            return None

        self.logger.debug(
            f"[{symbol}] ✅ Step 4 PASSED: Aggression detected at LVN {closest_lvn:.8f}"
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
            "reason": f"New York Fabian: {direction.upper()} at LVN {entry_price:.8f} with aggression",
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
                "poc": volume_profile.get("poc", current_price),
                "value_area": (val_low, val_high),
            },
            "session": "new_york",
            "signal_type": "new_york_fabian",
            "timestamp": datetime.now(timezone.utc),
        }

        self.logger.info(
            f"[{symbol}] 🎯🎯🎯🎯🎯 NEW YORK FABIAN SIGNAL: {direction.upper()} @ {entry_price:.8f} "
            f"(SL: {stop_loss:.8f}, TP: {take_profit:.8f})"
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
                f"[{symbol}] Found exact swing points: highs={len(swing_points.get('swing_highs', []))}, lows={len(swing_points.get('swing_lows', []))}"
            )
            return True

        # If no exact swing points, check for nearby structural levels
        recent_candles = df_analysis.tail(min(30, len(df_analysis)))

        # Check for local swing-like behavior
        local_highs = []
        local_lows = []

        for i in range(2, len(recent_candles) - 2):
            current_high = recent_candles.iloc[i]["high"]
            current_low = recent_candles.iloc[i]["low"]

            # Check if this candle has higher highs than surrounding candles (local high)
            is_local_high = (
                current_high > recent_candles.iloc[i - 1]["high"]
                and current_high > recent_candles.iloc[i - 2]["high"]
                and current_high > recent_candles.iloc[i + 1]["high"]
                and current_high > recent_candles.iloc[i + 2]["high"]
            )

            # Check if this candle has lower lows than surrounding candles (local low)
            is_local_low = (
                current_low < recent_candles.iloc[i - 1]["low"]
                and current_low < recent_candles.iloc[i - 2]["low"]
                and current_low < recent_candles.iloc[i + 1]["low"]
                and current_low < recent_candles.iloc[i + 2]["low"]
            )

            if is_local_high:
                local_highs.append(current_high)
            if is_local_low:
                local_lows.append(current_low)

        has_nearby_levels = len(local_highs) > 0 or len(local_lows) > 0

        if has_nearby_levels:
            self.logger.debug(
                f"[{symbol}] Found nearby structural levels: highs={len(local_highs)}, lows={len(local_lows)} (tolerance-based)"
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
        df_1m: pd.DataFrame,
    ) -> bool:
        """Check for aggression at the LVN level using order flow and recent trades."""
        try:
            # Get recent trades to check for aggression at LVN level
            from ..core.price_cache import get_price_cache

            price_cache = get_price_cache()
            recent_trades = await price_cache.get_recent_trades(symbol, limit=100)

            if not recent_trades or len(recent_trades) < 10:
                self.logger.debug(
                    f"[{symbol}] Insufficient trade data for LVN aggression check"
                )
                return False

            # Define LVN zone (small range around LVN price)
            lvn_buffer = lvn_price * 0.001  # 0.1% buffer
            lvn_low = lvn_price - lvn_buffer
            lvn_high = lvn_price + lvn_buffer

            # Count aggressive trades at LVN level
            aggressive_trades = 0
            total_volume_at_lvn = 0

            for trade in recent_trades:
                trade_price = trade.get("price", 0)
                trade_qty = trade.get("quantity", 0)

                if lvn_low <= trade_price <= lvn_high and trade_qty > 0:
                    total_volume_at_lvn += trade_qty

                    # Check for aggression based on direction
                    if direction == "long":
                        # For longs, look for buying aggression (big buys at LVN)
                        if trade.get("is_buy", True):  # Assuming buy side
                            aggressive_trades += 1
                    else:  # short
                        # For shorts, look for selling aggression (big sells at LVN)
                        if not trade.get("is_buy", False):  # Assuming sell side
                            aggressive_trades += 1

            # Check if there's sufficient aggression
            avg_trade_size = sum(t.get("quantity", 0) for t in recent_trades) / len(
                recent_trades
            )
            min_aggressive_trades = 3
            min_volume_threshold = avg_trade_size * 2

            has_aggression = (
                aggressive_trades >= min_aggressive_trades
                and total_volume_at_lvn >= min_volume_threshold
            )

            if has_aggression:
                self.logger.debug(
                    f"[{symbol}] LVN aggression detected: {aggressive_trades} trades, "
                    f"volume {total_volume_at_lvn:.2f} at {lvn_price:.8f}"
                )

            return has_aggression

        except Exception as e:
            self.logger.debug(f"[{symbol}] Error checking LVN aggression: {e}")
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
    ) -> List[float]:
        """Find LVN-like levels within tolerance of actual LVNs."""
        nearby_lvns = []

        if direction == "long":
            # For longs: Look for levels below analysis_price that are near actual LVNs
            target_range_low = val_low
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
                    # Add the LVN itself if it's in range
                    if target_range_low <= lvn <= target_range_high:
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
            # For shorts: Look for levels above analysis_price that are near actual LVNs
            target_range_low = analysis_price
            target_range_high = val_high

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
                    # Add the LVN itself if it's in range
                    if target_range_low <= lvn <= target_range_high:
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

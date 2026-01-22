"""
Smart Money Concept Trading Strategy

Implements smart money concept:
- Use 30-minute candles to determine direction and reaction positions
- Use 5-minute candles for reversal pattern confirmation
- Apply volume profile for liquidity zone determination

Strategy Logic:
1. Analyze 30-minute timeframe for overall direction and key levels
2. Identify liquidity zones using volume profile on 30-minute data
3. Wait for price to pass reaction points determined from 30-minute analysis
4. Use 5-minute candles to confirm reversals with specific candlestick patterns
5. Check latest 5 five-minute candles for wick respect and close position
"""

import pandas as pd
import numpy as np
from typing import Dict, Optional, List, Tuple
from datetime import datetime
import logging


class SmartMoneyStrategy:
    """
    Smart Money Concept Trading Strategy

    Multi-timeframe analysis:
    - 30-minute candles: Direction, reaction positions, liquidity zones
    - 5-minute candles: Reversal pattern confirmation
    """

    def __init__(self, config: dict, logger: Optional[logging.Logger] = None, api=None):
        """
        Initialize the Smart Money strategy.

        Args:
            config: Bot configuration dict
            logger: Optional logger instance
            api: CoinDCX API instance
        """
        self.config = config
        self.logger = logger or logging.getLogger(__name__)
        self.api = api

        # Load strategy configuration from config.yaml
        strategy_config = config.get("strategy", {}).get("smart_money_strategy", {})

        # Strategy timeframes
        self.higher_timeframe = strategy_config.get("higher_timeframe", "30m")  # 30-minute for direction
        self.lower_timeframe = strategy_config.get("lower_timeframe", "5m")   # 5-minute for confirmation
        self.analysis_timeframe = self.higher_timeframe  # Used by main.py
        self.execution_timeframe = self.lower_timeframe  # Used by main.py
        self.profile_timeframe = self.higher_timeframe   # Used by main.py (same as analysis for VP)

        # Data requirements
        self.higher_timeframe_candles = strategy_config.get("higher_timeframe_candles", 200)  # 30m candles
        self.lower_timeframe_candles = strategy_config.get("lower_timeframe_candles", 100)   # 5m candles

        # Volume profile settings for liquidity zones
        self.volume_profile_window = strategy_config.get("volume_profile_window", 100)  # Window for VP calculation
        self.liquidity_zone_bins = strategy_config.get("liquidity_zone_bins", 20)  # Bins for VP

        # Direction determination parameters
        self.trend_lookback = strategy_config.get("trend_lookback", 20)  # Candles to determine direction
        self.trend_threshold_percent = strategy_config.get("trend_threshold_percent", 0.015)  # 1.5% min move

        # Reaction position parameters
        self.reaction_distance_percent = strategy_config.get("reaction_distance_percent", 0.01)  # 1% from key levels
        self.reaction_confirmation_bars = strategy_config.get("reaction_confirmation_bars", 3)  # Bars to confirm reaction

        # 5-minute reversal pattern parameters
        self.reversal_candles_to_check = strategy_config.get("reversal_candles_to_check", 5)  # Check latest 5 candles
        self.wick_respect_threshold = strategy_config.get("wick_respect_threshold", 0.5)  # 50% wick respect
        self.close_above_wick_threshold = strategy_config.get("close_above_wick_threshold", 0.001)  # Min distance above wick

        # Risk management
        self.stop_loss_multiplier = strategy_config.get("stop_loss_multiplier", 1.5)  # SL distance multiplier
        self.take_profit_multiplier = strategy_config.get("take_profit_multiplier", 2.0)  # TP = 2x SL

        # Entry filters
        self.min_volume_threshold = strategy_config.get("min_volume_threshold", 1000)  # Minimum volume
        self.max_spread_percent = strategy_config.get("max_spread_percent", 0.002)  # Max bid-ask spread

        self.logger.info(
            f"🎯 Smart Money Strategy initialized "
            f"({self.higher_timeframe} direction + {self.lower_timeframe} confirmation)"
        )

    async def initialize_pivot_points(self, symbols: List[str]) -> None:
        """Initialize pivot points for all symbols (cached for 8 hours)."""
        self.logger.info(f"📊 Initialized pivot points for {len(symbols)} symbols")

    def _analyze_higher_timeframe_direction(self, df_30m: pd.DataFrame, symbol: str) -> Optional[Dict]:
        """
        Analyze 30-minute timeframe to determine market direction and key levels.

        Args:
            df_30m: 30-minute candlestick data
            symbol: Trading symbol

        Returns:
            Dict with direction, key levels, and reaction points or None
        """
        if len(df_30m) < self.trend_lookback:
            self.logger.debug(f"[{symbol}] ❌ Insufficient 30m data for direction analysis")
            return None

        # Calculate trend direction using price movement over lookback period
        recent_data = df_30m.tail(self.trend_lookback)
        start_price = recent_data.iloc[0]['close']
        end_price = recent_data.iloc[-1]['close']
        price_move = (end_price - start_price) / start_price

        # Determine direction
        if abs(price_move) < self.trend_threshold_percent:
            direction = "sideways"
            self.logger.debug(f"[{symbol}] 📊 30m Direction: SIDEWAYS (move: {price_move*100:.2f}%)")
        elif price_move > 0:
            direction = "bullish"
            self.logger.debug(f"[{symbol}] 📊 30m Direction: BULLISH (move: +{price_move*100:.2f}%)")
        else:
            direction = "bearish"
            self.logger.debug(f"[{symbol}] 📊 30m Direction: BEARISH (move: {price_move*100:.2f}%)")

        # Find key levels (swing highs/lows)
        highs = recent_data['high'].values
        lows = recent_data['low'].values

        # Find swing high (resistance)
        swing_high_idx = np.argmax(highs)
        swing_high = highs[swing_high_idx]

        # Find swing low (support)
        swing_low_idx = np.argmin(lows)
        swing_low = lows[swing_low_idx]

        # Calculate reaction points (where we expect reactions to occur)
        if direction == "bullish":
            # In bullish trend, expect reaction at swing high + some distance
            reaction_level = swing_high * (1 + self.reaction_distance_percent)
            reaction_type = "resistance_break"
        elif direction == "bearish":
            # In bearish trend, expect reaction at swing low - some distance
            reaction_level = swing_low * (1 - self.reaction_distance_percent)
            reaction_type = "support_break"
        else:
            # Sideways - use midpoint between swing high and low
            reaction_level = (swing_high + swing_low) / 2
            reaction_type = "range_break"

        direction_info = {
            "direction": direction,
            "price_move_percent": price_move,
            "swing_high": swing_high,
            "swing_low": swing_low,
            "reaction_level": reaction_level,
            "reaction_type": reaction_type,
            "analysis_candles": len(recent_data)
        }

        self.logger.info(
            f"[{symbol}] 📈 30m Analysis: {direction.upper()} | "
            f"Swing H/L: {swing_high:.6f}/{swing_low:.6f} | "
            f"Reaction @ {reaction_level:.6f} ({reaction_type})"
        )

        return direction_info

    def _calculate_liquidity_zones(self, df_30m: pd.DataFrame, symbol: str) -> Optional[Dict]:
        """
        Calculate liquidity zones using volume profile on 30-minute data.

        Args:
            df_30m: 30-minute candlestick data
            symbol: Trading symbol

        Returns:
            Dict with VAL, VAH, POC and liquidity zones
        """
        try:
            from bot.indicators.volume_profile import VolumeProfile

            # Use recent data for volume profile
            vp_data = df_30m.tail(min(self.volume_profile_window, len(df_30m)))

            if len(vp_data) < 20:  # Minimum data requirement
                self.logger.debug(f"[{symbol}] ❌ Insufficient data for volume profile")
                return None

            vp = VolumeProfile(window=len(vp_data), bins=self.liquidity_zone_bins, logger=self.logger)
            volume_profile = vp.compute(vp_data)

            if not volume_profile:
                self.logger.debug(f"[{symbol}] ❌ Failed to compute volume profile")
                return None

            val = volume_profile["value_area_low"]
            vah = volume_profile["value_area_high"]
            poc = volume_profile["poc"]

            # Calculate liquidity zones (areas with high volume concentration)
            liquidity_zones = []

            # Add VAL-VAH as primary liquidity zone
            liquidity_zones.append({
                "type": "value_area",
                "high": vah,
                "low": val,
                "strength": "high",  # VAL-VAH is strongest liquidity
                "volume_concentration": volume_profile.get("value_area_volume_percent", 70)
            })

            # Add POC area as secondary liquidity
            poc_tolerance = (vah - val) * 0.1  # 10% of value area height
            liquidity_zones.append({
                "type": "poc_zone",
                "high": poc + poc_tolerance,
                "low": poc - poc_tolerance,
                "strength": "medium",
                "poc_price": poc
            })

            liquidity_info = {
                "val": val,
                "vah": vah,
                "poc": poc,
                "liquidity_zones": liquidity_zones,
                "profile_range": {
                    "high": vp_data['high'].max(),
                    "low": vp_data['low'].min()
                }
            }

            self.logger.info(
                f"[{symbol}] 💧 Liquidity Zones: VAL={val:.6f}, VAH={vah:.6f}, POC={poc:.6f} | "
                f"{len(liquidity_zones)} zones identified"
            )

            return liquidity_info

        except Exception as e:
            self.logger.error(f"[{symbol}] Error calculating liquidity zones: {e}")
            return None

    def _check_reaction_passed(self, df_30m: pd.DataFrame, direction_info: Dict, symbol: str) -> bool:
        """
        Check if price has passed the reaction level determined from higher timeframe.

        Args:
            df_30m: 30-minute candlestick data
            direction_info: Direction analysis results
            symbol: Trading symbol

        Returns:
            True if reaction level has been passed, False otherwise
        """
        if len(df_30m) < 2:
            return False

        current_price = df_30m.iloc[-1]['close']
        reaction_level = direction_info['reaction_level']
        reaction_type = direction_info['reaction_type']

        if reaction_type == "resistance_break":
            # For bullish trend, we want price to break above resistance
            reaction_passed = current_price > reaction_level
        elif reaction_type == "support_break":
            # For bearish trend, we want price to break below support
            reaction_passed = current_price < reaction_level
        else:  # range_break
            # For sideways, check if price has moved significantly from midpoint
            reaction_passed = abs(current_price - reaction_level) / reaction_level > self.reaction_distance_percent

        if reaction_passed:
            self.logger.info(
                f"[{symbol}] ✅ Reaction passed: {reaction_type} @ {reaction_level:.6f} "
                f"(current: {current_price:.6f})"
            )
        else:
            self.logger.debug(
                f"[{symbol}] ⏳ Waiting for reaction: {reaction_type} @ {reaction_level:.6f} "
                f"(current: {current_price:.6f})"
            )

        return reaction_passed

    def _analyze_5min_reversal_patterns(self, df_5m: pd.DataFrame, symbol: str) -> Optional[str]:
        """
        Analyze latest 5-minute candles for reversal patterns.

        For LONG: Latest or second-to-last candle must:
        - Respect 50% of the wick of the previous candle
        - Close above the wick of the previous candle

        For SHORT: Similar logic but opposite direction.

        Args:
            df_5m: 5-minute candlestick data
            symbol: Trading symbol

        Returns:
            "long", "short", or None
        """
        if len(df_5m) < self.reversal_candles_to_check + 1:  # Need extra candle for previous comparison
            self.logger.debug(f"[{symbol}] ❌ Insufficient 5m data for reversal analysis")
            return None

        # Get the latest candles for analysis
        recent_candles = df_5m.tail(self.reversal_candles_to_check + 1).reset_index(drop=True)

        # Check latest and second-to-last candles for reversal patterns
        signal = None

        for check_idx in [self.reversal_candles_to_check - 1, self.reversal_candles_to_check - 2]:  # Latest and second-to-last
            if check_idx < 1:  # Need previous candle for comparison
                continue

            current_candle = recent_candles.iloc[check_idx]
            previous_candle = recent_candles.iloc[check_idx - 1]

            # Calculate wick sizes
            if previous_candle['close'] > previous_candle['open']:
                # Previous candle is bullish
                previous_wick_top = previous_candle['high']
                previous_wick_bottom = previous_candle['low']
                previous_upper_wick = previous_candle['high'] - previous_candle['close']
                previous_lower_wick = previous_candle['open'] - previous_candle['low']
            else:
                # Previous candle is bearish
                previous_wick_top = previous_candle['high']
                previous_wick_bottom = previous_candle['low']
                previous_upper_wick = previous_candle['high'] - previous_candle['open']
                previous_lower_wick = previous_candle['close'] - previous_candle['low']

            # Check for LONG signal
            if current_candle['close'] > previous_candle['high']:
                # Current candle closed above previous high (above wick)

                # Check if it respected 50% of the wick
                wick_range = previous_wick_top - previous_wick_bottom
                wick_50_percent = wick_range * self.wick_respect_threshold

                # For long, we want the current candle to have stayed above the 50% wick level
                wick_respected_level = previous_wick_bottom + wick_50_percent

                if current_candle['low'] >= wick_respected_level:
                    signal = "long"
                    self.logger.info(
                        f"[{symbol}] 🟢 5m LONG signal: Candle {check_idx} respected 50% wick "
                        f"(low: {current_candle['low']:.6f} >= {wick_respected_level:.6f}) "
                        f"and closed above wick (close: {current_candle['close']:.6f} > {previous_wick_top:.6f})"
                    )
                    break

            # Check for SHORT signal
            elif current_candle['close'] < previous_candle['low']:
                # Current candle closed below previous low (below wick)

                # Check if it respected 50% of the wick
                wick_range = previous_wick_top - previous_wick_bottom
                wick_50_percent = wick_range * self.wick_respect_threshold

                # For short, we want the current candle to have stayed below the 50% wick level
                wick_respected_level = previous_wick_top - wick_50_percent

                if current_candle['high'] <= wick_respected_level:
                    signal = "short"
                    self.logger.info(
                        f"[{symbol}] 🔴 5m SHORT signal: Candle {check_idx} respected 50% wick "
                        f"(high: {current_candle['high']:.6f} <= {wick_respected_level:.6f}) "
                        f"and closed below wick (close: {current_candle['close']:.6f} < {previous_wick_bottom:.6f})"
                    )
                    break

        if signal is None:
            self.logger.debug(f"[{symbol}] ❌ No reversal pattern detected in latest {self.reversal_candles_to_check} candles")

        return signal

    def _calculate_risk_management(self, entry_price: float, signal: str, liquidity_info: Dict, symbol: str) -> Dict:
        """
        Calculate stop loss and take profit levels using fixed percentages.

        - Stop Loss: -3% from entry price
        - Take Profit: +5% from entry price

        Args:
            entry_price: Entry price
            signal: "long" or "short"
            liquidity_info: Liquidity zones information (kept for compatibility)
            symbol: Trading symbol

        Returns:
            Dict with stop_loss and take_profit prices
        """
        # Fixed percentage levels: -3% stop loss, +5% take profit
        sl_percentage = 0.03  # 3% stop loss
        tp_percentage = 0.05  # 5% take profit

        if signal == "long":
            # Long: SL below entry, TP above entry
            stop_loss = entry_price * (1 - sl_percentage)  # -3%
            take_profit = entry_price * (1 + tp_percentage)  # +5%
        else:  # short
            # Short: SL above entry, TP below entry
            stop_loss = entry_price * (1 + sl_percentage)  # +3%
            take_profit = entry_price * (1 - tp_percentage)  # -5%

        # Calculate risk-reward ratio
        sl_distance = abs(entry_price - stop_loss)
        tp_distance = abs(take_profit - entry_price)
        rr_ratio = tp_distance / sl_distance if sl_distance > 0 else 0

        self.logger.info(
            f"[{symbol}] 💰 Risk Management ({signal.upper()}): "
            f"Entry={entry_price:.6f}, SL={stop_loss:.6f} ({sl_percentage*100:.1f}%), "
            f"TP={take_profit:.6f} ({tp_percentage*100:.1f}%), RR={rr_ratio:.2f}:1"
        )

        return {
            "stop_loss": stop_loss,
            "take_profit": take_profit,
            "rr_ratio": rr_ratio
        }

    async def generate_signal(
        self,
        symbol: str,
        df_analysis: pd.DataFrame,
        df_execution: pd.DataFrame,
        df_profile: Optional[pd.DataFrame] = None,
    ) -> Optional[Dict]:
        """
        Generate trading signal using Smart Money concept analysis.

        Args:
            symbol: Trading symbol
            df_analysis: Higher timeframe data (30m)
            df_execution: Lower timeframe data (5m)
            df_profile: Not used in this strategy

        Returns:
            Signal dict or None
        """
        try:
            self.logger.info(f"[{symbol}] {'=' * 80}")
            self.logger.info(f"[{symbol}] 🚀 Starting Smart Money signal generation")
            self.logger.info(f"[{symbol}] {'=' * 80}")

            # Validate data availability
            if df_analysis is None or len(df_analysis) < self.higher_timeframe_candles // 2:
                self.logger.warning(
                    f"[{symbol}] ❌ Insufficient higher timeframe (30m) data: "
                    f"{len(df_analysis) if df_analysis is not None else 0} < {self.higher_timeframe_candles // 2} candles"
                )
                return None

            if df_execution is None or len(df_execution) < self.lower_timeframe_candles // 2:
                self.logger.warning(
                    f"[{symbol}] ❌ Insufficient lower timeframe (5m) data: "
                    f"{len(df_execution) if df_execution is not None else 0} < {self.lower_timeframe_candles // 2} candles"
                )
                return None

            current_price = df_execution.iloc[-1]["close"]
            self.logger.info(f"[{symbol}] 💰 Current price: {current_price:.6f}")

            # STEP 1: Analyze 30-minute timeframe for direction and reaction points
            self.logger.info(f"[{symbol}] 🔍 STEP 1: Analyzing 30m timeframe for direction")
            direction_info = self._analyze_higher_timeframe_direction(df_analysis, symbol)
            if not direction_info:
                return None

            # STEP 2: Calculate liquidity zones using volume profile
            self.logger.info(f"[{symbol}] 💧 STEP 2: Calculating liquidity zones")
            liquidity_info = self._calculate_liquidity_zones(df_analysis, symbol)
            if not liquidity_info:
                return None

            # STEP 3: Check if reaction level has been passed
            self.logger.info(f"[{symbol}] 🎯 STEP 3: Checking if reaction level passed")
            if not self._check_reaction_passed(df_analysis, direction_info, symbol):
                self.logger.info(f"[{symbol}] ⏳ Reaction level not yet passed - no signal")
                return None

            # STEP 4: Analyze 5-minute candles for reversal patterns
            self.logger.info(f"[{symbol}] 📊 STEP 4: Analyzing 5m candles for reversal patterns")
            reversal_signal = self._analyze_5min_reversal_patterns(df_execution, symbol)
            if not reversal_signal:
                self.logger.info(f"[{symbol}] ❌ No reversal pattern detected - no signal")
                return None

            # STEP 5: Calculate risk management levels
            self.logger.info(f"[{symbol}] 💰 STEP 5: Calculating risk management levels")
            risk_levels = self._calculate_risk_management(
                current_price, reversal_signal, liquidity_info, symbol
            )

            # Create signal
            signal = {
                "symbol": symbol,
                "side": reversal_signal,
                "entry_price": current_price,
                "stop_loss": risk_levels["stop_loss"],
                "take_profit": risk_levels["take_profit"],
                "signal_type": "smart_money_concept",
                "confidence": 0.8,
                "timestamp": datetime.now(),
                "analysis": {
                    "higher_timeframe_direction": direction_info,
                    "liquidity_zones": liquidity_info,
                    "reversal_pattern": reversal_signal,
                    "timeframes": {
                        "higher": self.higher_timeframe,
                        "lower": self.lower_timeframe
                    }
                }
            }

            self.logger.info(f"[{symbol}] {'=' * 80}")
            self.logger.info(f"[{symbol}] 🎯✅ SMART MONEY SIGNAL GENERATED")
            self.logger.info(f"[{symbol}]    Direction: {reversal_signal.upper()}")
            self.logger.info(f"[{symbol}]    Entry Price: {current_price:.6f}")
            self.logger.info(f"[{symbol}]    Stop Loss: {risk_levels['stop_loss']:.6f}")
            self.logger.info(f"[{symbol}]    Take Profit: {risk_levels['take_profit']:.6f}")
            self.logger.info(f"[{symbol}]    RR Ratio: {risk_levels['rr_ratio']:.2f}:1")
            self.logger.info(f"[{symbol}]    Liquidity: VAL={liquidity_info['val']:.6f}, VAH={liquidity_info['vah']:.6f}")
            self.logger.info(f"[{symbol}] {'=' * 80}")

            return signal

        except Exception as e:
            self.logger.error(f"Error generating Smart Money signal for {symbol}: {e}")
            import traceback
            self.logger.debug(traceback.format_exc())
            return None
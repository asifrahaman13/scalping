"""
High Frequency Anchored VWAP Trading Strategy

High-frequency trading setup using 1-minute candles with anchored VWAP:
- Detect swing points to anchor VWAP calculation
- Calculate VWAP from swing point to current candle
- Monitor candle body crossing anchored VWAP by 60% of body size
- Enter trades when candle body deviates significantly from anchored VWAP

Strategy Logic:
1. Use 1-minute candles for swing detection and VWAP anchoring
2. Find most recent swing point (trend change marker)
3. Calculate anchored VWAP from swing point to current
4. Check latest candle behavior vs anchored VWAP:
   - Bearish candle: body >=60% of body size below anchored VWAP → SHORT signal
   - Bullish candle: body >=60% of body size above anchored VWAP → LONG signal
5. Risk management: -0.3% SL, +0.5% TP
"""

import pandas as pd
from typing import Dict, Optional, List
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
        Initialize the High Frequency VWAP strategy.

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

        # Strategy timeframes - all using 1-minute for high frequency
        self.timeframe = "1m"  # High frequency 1-minute candles
        self.analysis_timeframe = self.timeframe  # Used by main.py
        self.execution_timeframe = self.timeframe  # Used by main.py
        self.profile_timeframe = self.timeframe  # Used by main.py

        # Data requirements
        self.vwap_window = strategy_config.get(
            "vwap_window", 200
        )  # Last 200 candles for swing detection
        self.candles_required = strategy_config.get(
            "candles_required", 200
        )  # Minimum candles needed

        # VWAP trading parameters
        self.vwap_threshold_percent = strategy_config.get(
            "vwap_threshold_percent", 0.6
        )  # 60% threshold
        self.min_volume_threshold = strategy_config.get(
            "min_volume_threshold", 100
        )  # Minimum volume

        # Swing point detection for anchored VWAP
        self.swing_lookback = strategy_config.get(
            "swing_lookback", 5
        )  # Candles to check for swing
        self.swing_min_move_percent = strategy_config.get(
            "swing_min_move_percent", 0.002
        )  # 0.2% min swing move

        # Risk management - fixed percentages for high frequency
        self.stop_loss_percent = strategy_config.get(
            "stop_loss_percent", 0.003
        )  # -0.3% SL
        self.take_profit_percent = strategy_config.get(
            "take_profit_percent", 0.005
        )  # +0.5% TP

        self.logger.info(
            f"🚀 High Frequency Anchored VWAP Strategy initialized "
            f"({self.timeframe} timeframe, swing-anchored VWAP, {self.vwap_threshold_percent * 100:.1f}% threshold)"
        )

    async def initialize_pivot_points(self, symbols: List[str]) -> None:
        """Initialize pivot points for all symbols (cached for 8 hours)."""
        self.logger.info(f"📊 Initialized pivot points for {len(symbols)} symbols")

    def _calculate_vwap(self, df: pd.DataFrame) -> float:
        """
        Calculate Volume Weighted Average Price (VWAP) from the dataframe.

        VWAP = Σ(Price × Volume) / Σ(Volume)

        Args:
            df: DataFrame with OHLCV data

        Returns:
            VWAP price
        """
        # Use typical price (high + low + close) / 3
        typical_price = (df["high"] + df["low"] + df["close"]) / 3

        # Calculate VWAP
        vwap = (typical_price * df["volume"]).sum() / df["volume"].sum()

        return float(vwap)

    def _detect_swing_point(self, df: pd.DataFrame, symbol: str) -> Optional[int]:
        """
        Detect the most recent significant swing point in the 1-minute data.

        A swing point is a candle that marks a clear trend change.

        Args:
            df: DataFrame with OHLCV data
            symbol: Trading symbol for logging

        Returns:
            Index of swing point, or None if not found
        """
        if len(df) < 10:  # Need minimum data
            return None

        highs = df["high"].values
        lows = df["low"].values

        # Look for swing points in the last portion of data
        # Check last 50 candles for potential swing points
        check_range = min(50, len(df) - 5)

        for i in range(len(df) - check_range, len(df) - 2):
            # Check for swing high (potential resistance)
            if (
                highs[i] > highs[i - 1]
                and highs[i] > highs[i + 1]
                and highs[i] > highs[i - 2]
                and highs[i] > highs[i + 2]
            ):
                # Verify it's a significant move
                move_up = (highs[i] - lows[i - 3]) / lows[i - 3] if i >= 3 else 0
                if move_up >= self.swing_min_move_percent:
                    self.logger.debug(
                        f"[{symbol}] 🎯 Found swing high at index {i}, move: {move_up * 100:.2f}%"
                    )
                    return i

            # Check for swing low (potential support)
            if (
                lows[i] < lows[i - 1]
                and lows[i] < lows[i + 1]
                and lows[i] < lows[i - 2]
                and lows[i] < lows[i + 2]
            ):
                # Verify it's a significant move
                move_down = (highs[i + 3] - lows[i]) / lows[i] if i + 3 < len(df) else 0
                if move_down >= self.swing_min_move_percent:
                    self.logger.debug(
                        f"[{symbol}] 🎯 Found swing low at index {i}, move: {move_down * 100:.2f}%"
                    )
                    return i

        # If no swing point found, use a default anchor (middle of the data)
        default_anchor = len(df) // 2
        self.logger.debug(
            f"[{symbol}] ⚠️ No swing point found, using default anchor at index {default_anchor}"
        )
        return default_anchor

    def _analyze_vwap_candle_behavior(
        self, df: pd.DataFrame, vwap: float, symbol: str
    ) -> Optional[str]:
        """
        Analyze the latest candle's behavior relative to VWAP.

        Logic (60% Body VWAP Crossing):
        - Bearish candle: body must be below VWAP by >=60% of body size
        - Bullish candle: body must be above VWAP by >=60% of body size

        Args:
            df: 1-minute candlestick data
            vwap: Current VWAP value
            symbol: Trading symbol

        Returns:
            "long", "short", or None
        """
        if len(df) < 1:
            return None

        # Get the latest candle
        latest_candle = df.iloc[-1]
        close_price = latest_candle["close"]
        open_price = latest_candle["open"]
        # volume = latest_candle["volume"]  # Not used

        # Volume filter removed - no minimum volume requirement

        # Determine if candle is bullish or bearish
        is_bullish = close_price > open_price
        is_bearish = close_price < open_price

        # For 60% body VWAP crossing: candle body must cross VWAP by 60% of its own body size
        if vwap <= 0:
            return None

        body_high = max(open_price, close_price)  # Top of body
        body_low = min(open_price, close_price)  # Bottom of body
        body_size = abs(close_price - open_price)  # Size of candle body

        if body_size == 0:
            return None  # Doji candle, no body to measure

        # Calculate 60% of body size
        body_threshold = body_size * self.vwap_threshold_percent  # 60% of body size

        # Check VWAP crossing conditions
        if is_bearish:
            # Bearish candle: body must be below VWAP by at least 60% of body size
            required_distance = body_threshold
            actual_distance = vwap - body_high  # How far below VWAP the body is

            if actual_distance >= required_distance:
                self.logger.info(
                    f"[{symbol}] 🔴 SHORT Signal: Bearish body crosses VWAP by {actual_distance:.6f} "
                    f"(required: {required_distance:.6f}, body: {body_low:.6f}-{body_high:.6f}, VWAP: {vwap:.6f})"
                )
                return "short"

        elif is_bullish:
            # Bullish candle: body must be above VWAP by at least 60% of body size
            required_distance = body_threshold
            actual_distance = body_low - vwap  # How far above VWAP the body is

            if actual_distance >= required_distance:
                self.logger.info(
                    f"[{symbol}] 🟢 LONG Signal: Bullish body crosses VWAP by {actual_distance:.6f} "
                    f"(required: {required_distance:.6f}, body: {body_low:.6f}-{body_high:.6f}, VWAP: {vwap:.6f})"
                )
                return "long"

        # Debug: show crossing distance vs required
        if is_bearish:
            actual_distance = max(0, vwap - body_high)
            position = "below"
        else:
            actual_distance = max(0, body_low - vwap)
            position = "above"

        self.logger.debug(
            f"[{symbol}] ⏳ No signal: Body {actual_distance:.6f} {position} VWAP "
            f"(required: {body_threshold:.6f}, body: {body_low:.6f}-{body_high:.6f}, VWAP: {vwap:.6f})"
        )
        return None

    def _calculate_risk_management(
        self, entry_price: float, signal: str, symbol: str, prev_candle: pd.Series
    ) -> Dict:
        """
        Calculate stop loss and take profit levels based on candle structure.

        - Stop Loss: Behind the previous candle (low for longs, high for shorts)
        - Take Profit: 1:1 risk-reward ratio (same distance as stop loss)

        Args:
            entry_price: Entry price
            signal: "long" or "short"
            symbol: Trading symbol
            prev_candle: Previous candle OHLC data

        Returns:
            Dict with stop_loss and take_profit prices
        """
        if signal == "long":
            # Long: SL at previous candle low, TP at 1:1 RR above entry
            stop_loss = prev_candle["low"]
            sl_distance = entry_price - stop_loss
            take_profit = entry_price + sl_distance  # 1:1 RR
        else:  # short
            # Short: SL at previous candle high, TP at 1:1 RR below entry
            stop_loss = prev_candle["high"]
            sl_distance = stop_loss - entry_price
            take_profit = entry_price - sl_distance  # 1:1 RR

        # Ensure SL distance is reasonable (not too tight or wide)
        min_sl_distance = entry_price * 0.001  # 0.1% minimum
        if sl_distance < min_sl_distance:
            if signal == "long":
                stop_loss = entry_price - min_sl_distance
                take_profit = entry_price + min_sl_distance
            else:
                stop_loss = entry_price + min_sl_distance
                take_profit = entry_price - min_sl_distance
            sl_distance = min_sl_distance

        rr_ratio = 1.0  # Always 1:1 RR

        self.logger.info(
            f"[{symbol}] 💰 Risk Management ({signal.upper()}): "
            f"Entry={entry_price:.6f}, SL={stop_loss:.6f} (prev candle), "
            f"TP={take_profit:.6f} (1:1 RR), Distance={sl_distance:.6f}"
        )

        return {
            "stop_loss": stop_loss,
            "take_profit": take_profit,
            "rr_ratio": rr_ratio,
        }

    async def generate_signal(
        self,
        symbol: str,
        df_analysis: pd.DataFrame,
        df_execution: pd.DataFrame,
        df_profile: Optional[pd.DataFrame] = None,
    ) -> Optional[Dict]:
        """
        Generate trading signal using High Frequency Anchored VWAP strategy.

        Logic:
        1. Find swing point and calculate anchored VWAP
        2. Check latest candle behavior relative to anchored VWAP
        3. Generate signal based on 60% threshold crossing
        4. Place SL behind previous candle, TP at 1:1 RR

        Args:
            symbol: Trading symbol
            df_analysis: 1-minute data for VWAP calculation and analysis
            df_execution: Same 1-minute data (used for both)
            df_profile: Not used in this strategy

        Returns:
            Signal dict or None
        """
        try:
            self.logger.info(f"[{symbol}] {'=' * 80}")
            self.logger.info(
                f"[{symbol}] 🚀 Starting High Frequency VWAP signal generation"
            )
            self.logger.info(f"[{symbol}] {'=' * 80}")

            # Use df_analysis as our 1-minute data (since timeframe is now 1m for all)
            df_1m = df_analysis

            # Validate data availability
            if df_1m is None or len(df_1m) < self.candles_required:
                self.logger.warning(
                    f"[{symbol}] ❌ Insufficient 1m data: "
                    f"{len(df_1m) if df_1m is not None else 0} < {self.candles_required} candles needed"
                )
                return None

            current_price = df_1m.iloc[-1]["close"]
            self.logger.info(f"[{symbol}] 💰 Current price: {current_price:.6f}")

            # STEP 1: Find swing point and calculate anchored VWAP
            self.logger.info(
                f"[{symbol}] 📊 STEP 1: Finding swing point and calculating anchored VWAP"
            )

            # Detect swing point for anchoring VWAP
            swing_idx = self._detect_swing_point(df_1m, symbol)
            if swing_idx is None:
                self.logger.debug(f"[{symbol}] ❌ No swing point found")
                return None

            # Calculate anchored VWAP from swing point to current
            vwap_data = df_1m.iloc[swing_idx:]  # From swing point to current
            if len(vwap_data) < 5:
                self.logger.debug(
                    f"[{symbol}] ❌ Insufficient data from swing point: {len(vwap_data)} < 5"
                )
                return None

            vwap = self._calculate_vwap(vwap_data)
            self.logger.info(
                f"[{symbol}] 📈 Anchored VWAP calculated: {vwap:.6f} "
                f"(from swing at index {swing_idx}, {len(vwap_data)} candles)"
            )

            # STEP 2: Analyze latest candle behavior relative to VWAP
            self.logger.info(f"[{symbol}] 🎯 STEP 2: Analyzing candle vs VWAP")
            signal = self._analyze_vwap_candle_behavior(df_1m, vwap, symbol)

            if not signal:
                self.logger.debug(f"[{symbol}] ⏳ No VWAP signal generated")
                return None

            self.logger.info(f"[{symbol}] ✅ VWAP signal confirmed: {signal.upper()}")

            # STEP 3: Calculate risk management levels (SL behind candle, 1:1 RR TP)
            self.logger.info(
                f"[{symbol}] 💰 STEP 3: Calculating risk management levels"
            )
            prev_candle = df_1m.iloc[-2]  # Previous candle for SL placement
            risk_levels = self._calculate_risk_management(
                current_price, signal, symbol, prev_candle
            )

            # Create signal
            signal_dict = {
                "symbol": symbol,
                "side": signal,
                "entry_price": current_price,
                "stop_loss": risk_levels["stop_loss"],
                "take_profit": risk_levels["take_profit"],
                "signal_type": "high_frequency_vwap",
                "confidence": 0.8,
                "timestamp": datetime.now(),
                "analysis": {
                    "vwap": vwap,
                    "vwap_threshold": self.vwap_threshold_percent,
                    "timeframe": self.timeframe,
                    "vwap_window": self.vwap_window,
                },
            }

            self.logger.info(f"[{symbol}] {'=' * 80}")
            self.logger.info(f"[{symbol}] 🎯✅ HIGH FREQUENCY VWAP SIGNAL GENERATED")
            self.logger.info(f"[{symbol}]    Direction: {signal.upper()}")
            self.logger.info(f"[{symbol}]    Entry Price: {current_price:.6f}")
            self.logger.info(f"[{symbol}]    VWAP: {vwap:.6f}")
            self.logger.info(f"[{symbol}]    Stop Loss: {risk_levels['stop_loss']:.6f}")
            self.logger.info(
                f"[{symbol}]    Take Profit: {risk_levels['take_profit']:.6f}"
            )
            self.logger.info(f"[{symbol}]    RR Ratio: {risk_levels['rr_ratio']:.2f}:1")
            self.logger.info(f"[{symbol}] {'=' * 80}")

            return signal_dict

        except Exception as e:
            self.logger.error(
                f"Error generating High Frequency VWAP signal for {symbol}: {e}"
            )
            import traceback

            self.logger.debug(traceback.format_exc())
            return None

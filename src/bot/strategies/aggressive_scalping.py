"""
Trend + Momentum + Support/Resistance Breakout Strategy

This strategy combines trend following, momentum analysis, and support/resistance breakouts:

Indicators:
- EMA Ribbon: Fast EMAs (9, 21) and Slow EMAs (50, 100)
- RSI (14): Oversold/overbought levels
- VWAP: Volume-weighted average price
- ATR (14): Dynamic stop-loss sizing

Entry Logic:
LONG ENTRY:
1. Price above EMA ribbon and VWAP
2. RSI < 65 (not overbought)
3. Small pullback to EMA9/21 support
4. Confirm candle closes bullish
5. Optional: Volume spike > 1.5x average

SHORT ENTRY:
1. Price below EMA ribbon and VWAP
2. RSI > 35 (not oversold)
3. Small pullback to EMA9/21 resistance
4. Confirm candle closes bearish
5. Optional: Volume spike > 1.5x average
"""

import pandas as pd
from typing import Dict, Optional, List
from datetime import datetime, time, timezone
import logging

from ..indicators.ema import EMA
from ..indicators.rsi import RSI
from ..indicators.vwap import VWAP
from ..indicators.atr import ATR


class AggressiveScalpingStrategy:
    """
    Trend + Momentum + Support/Resistance Breakout Strategy

    This strategy combines trend following, momentum analysis, and support/resistance breakouts.
    """

    def __init__(self, config: dict, logger: Optional[logging.Logger] = None, api=None):
        """
        Initialize the trend breakout strategy.

        Args:
            config: Bot configuration dict
            logger: Optional logger instance
            api: CoinDCX API instance for fallback REST calls
        """
        self.config = config
        self.logger = logger or logging.getLogger(__name__)
        self.api = api

        # Strategy config
        strategy_config = config.get("strategy", {}).get("aggressive_scalping", {})
        self.enabled = strategy_config.get("enabled", True)

        # Indicator configurations
        self.ema_periods = [9, 21, 50, 100]  # EMA periods for ribbon
        self.rsi_period = strategy_config.get("rsi_period", 14)
        self.atr_period = strategy_config.get("atr_period", 14)

        # RSI thresholds
        self.rsi_oversold = strategy_config.get("rsi_oversold", 35)
        self.rsi_overbought = strategy_config.get("rsi_overbought", 65)

        # Volume spike threshold
        self.volume_spike_multiplier = strategy_config.get(
            "volume_spike_multiplier", 1.5
        )

        # Pullback detection
        self.pullback_tolerance_pct = strategy_config.get(
            "pullback_tolerance_pct", 0.002
        )  # 0.2%

        # Risk management
        risk_config = config.get("risk_management", {})
        self.stop_loss_atr_multiplier = strategy_config.get(
            "stop_loss_atr_multiplier", 1.5
        )
        self.take_profit_atr_multiplier = strategy_config.get(
            "take_profit_atr_multiplier", 3.0
        )

        # Timeframe config
        self.analysis_timeframe = strategy_config.get("analysis_timeframe", "5m")
        self.execution_timeframe = strategy_config.get("execution_timeframe", "1m")
        self.profile_timeframe = (
            self.analysis_timeframe
        )  # Same as analysis for compatibility (no separate profile needed)

        # Initialize indicators
        self.ema = EMA(self.ema_periods)
        self.rsi = RSI(self.rsi_period)
        self.vwap = VWAP()
        self.atr = ATR({"indicators": {"atr": {"period": self.atr_period}}})

        # Session times (UTC)
        self.new_york_open = time(12, 00)  # 9:30 AM EST = 1:30 PM UTC
        self.new_york_close = time(23, 59)  # 4:00 PM EST = 8:00 PM UTC
        self.london_open = time(0, 0)  # 8:00 AM GMT = 8:00 AM UTC
        self.london_close = time(11, 59)  # 4:30 PM GMT = 4:30 PM UTC

    async def initialize_pivot_points(self, symbols: List[str]) -> None:
        """
        Initialize pivot points for all symbols on startup.

        This method is called by main.py but not needed for trend-based strategy.
        Kept for compatibility.
        """
        # Trend-based strategy doesn't need pivot points
        self.logger.debug("Trend strategy: Skipping pivot point initialization")
        pass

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

    async def _check_minimum_liquidity(self, symbol: str) -> bool:
        """
        Check if symbol has sufficient liquidity for reliable scalping using real-time data.

        Scalping requires good liquidity for:
        - Tight spreads
        - Low slippage
        - Reliable order flow
        - Quick entries/exits

        Uses real-time websocket data instead of historical candles.

        Args:
            symbol: Trading symbol

        Returns:
            True if liquidity meets minimum requirements
        """
        try:
            from ..core.price_cache import get_price_cache

            # Liquidity thresholds for scalping (configurable for balancing quality vs quantity)
            # Check config for permissive mode (default: strict)
            liquidity_mode = self.config.get("trading", {}).get(
                "liquidity_mode", "strict"
            )

            # If liquidity mode is permissive, return True.(we can trade anything even if the liquidity is not good)
            if liquidity_mode == "permissive":
                # Relaxed thresholds for more opportunities (but higher risk)
                # max_spread_pct = 2.0  # Maximum 2.0% spread
                # min_depth_usdt = 2000  # Minimum $2k depth
                # min_trade_volume = 10  # Minimum 10 units traded
                return True
            else:
                # Strict thresholds (default) - high quality but fewer signals
                max_spread_pct = 1.0  # Maximum 1.0% spread
                min_depth_usdt = 5000  # Minimum $5k depth
                min_trade_volume = 25  # Minimum 25 units traded

            price_cache = get_price_cache()

            # Get real-time order book data
            order_book = await price_cache.get_order_book(symbol)
            if not order_book:
                self.logger.debug(f"[{symbol}] 📊 No order book data available")
                return False

            # Get recent trades for volume assessment
            recent_trades = await price_cache.get_recent_trades(symbol, limit=50)

            # Analyze order book depth and spread
            bids = order_book.get("bids", [])
            asks = order_book.get("asks", [])

            if not bids or not asks:
                self.logger.debug(f"[{symbol}] 📊 Order book data: {order_book}")
                self.logger.debug(f"[{symbol}] 📊 Bids: {bids}")
                self.logger.debug(f"[{symbol}] 📊 Incomplete order book data")
                return False

            # Calculate spread (as percentage)
            best_bid = bids[0][0] if bids else 0
            best_ask = asks[0][0] if asks else float("inf")
            spread_pct = (
                ((best_ask - best_bid) / best_bid) * 100
                if best_bid > 0
                else float("inf")
            )

            # Calculate order book depth (top 5 levels)
            bid_volume_top5 = sum(size for _, size in bids[:5])
            ask_volume_top5 = sum(size for _, size in asks[:5])
            total_depth_top5 = bid_volume_top5 + ask_volume_top5

            # Calculate order book imbalance
            imbalance = (
                abs(bid_volume_top5 - ask_volume_top5)
                / (bid_volume_top5 + ask_volume_top5)
                if (bid_volume_top5 + ask_volume_top5) > 0
                else 0
            )

            # Calculate recent trade volume (last 50 trades)
            recent_trade_volume = sum(
                trade.get("quantity", 0) for trade in recent_trades
            )

            # Get current price for USDT conversion
            current_price = await price_cache.get_price(symbol) or best_bid
            depth_usdt = total_depth_top5 * current_price if current_price else 0

            # Assess liquidity
            spread_ok = spread_pct <= max_spread_pct
            depth_ok = depth_usdt >= min_depth_usdt
            volume_ok = recent_trade_volume >= min_trade_volume

            liquidity_ok = spread_ok and depth_ok and volume_ok

            if not liquidity_ok:
                self.logger.debug(
                    f"[{symbol}] 📊 Insufficient liquidity: "
                    f"spread={spread_pct:.2f}%, depth=${depth_usdt:.0f}, "
                    f"recent_trades={recent_trade_volume:.1f} "
                    f"(required: spread≤{max_spread_pct}%, depth≥${min_depth_usdt:.0f}, volume≥{min_trade_volume})"
                )
                return False

            self.logger.debug(
                f"[{symbol}] ✅ Liquidity sufficient: "
                f"spread={spread_pct:.2f}%, depth=${depth_usdt:.0f}, "
                f"recent_trades={recent_trade_volume:.1f}, imbalance={imbalance:.2f} "
                f"(meets scalping requirements)"
            )
            return True

        except Exception as e:
            self.logger.debug(f"[{symbol}] Error checking liquidity: {e}")
            return False  # Conservative approach - skip on error

    def _is_valid_session(self, timestamp: Optional[datetime] = None) -> bool:
        """Check if current time is within valid trading session.

        Args:
            timestamp: Optional datetime to check session for (for backtesting).
                       If None, uses current UTC time.
        """
        session = self._get_current_session(timestamp)
        return session in ["new_york", "london"]

    def analyze_trend_and_momentum(
        self,
        df_analysis: pd.DataFrame,
        symbol: Optional[str] = None,
    ) -> Dict[str, any]:  # pyright: ignore[reportGeneralTypeIssues]
        """
        Analyze trend using EMA ribbon and momentum using RSI and VWAP.

        Args:
            df_analysis: Analysis timeframe candles
            symbol: Trading symbol

        Returns:
            Dict with trend and momentum analysis
        """
        if len(df_analysis) < 100:  # Need enough data for EMAs
            return {
                "trend_direction": None,
                "rsi_value": None,
                "vwap_value": None,
                "ema_alignment": False,
                "momentum_signal": None,
            }

        # Calculate EMAs
        ema_values = self.ema.calculate(df_analysis)

        # Determine trend direction from EMA alignment
        trend_direction = self.ema.get_trend_direction(ema_values)

        # Calculate RSI
        rsi_value = self.rsi.calculate(df_analysis)

        # Calculate VWAP
        vwap_value = self.vwap.calculate(df_analysis)

        # Check EMA alignment
        ema_alignment = trend_direction is not None

        # Determine momentum signal
        momentum_signal = None
        if rsi_value is not None:
            if rsi_value <= self.rsi_oversold and self.rsi.is_rising(df_analysis):
                momentum_signal = "bullish"
            elif rsi_value >= self.rsi_overbought and self.rsi.is_falling(df_analysis):
                momentum_signal = "bearish"

        return {
            "trend_direction": trend_direction,
            "rsi_value": rsi_value,
            "vwap_value": vwap_value,
            "ema_alignment": ema_alignment,
            "momentum_signal": momentum_signal,
            "ema_values": ema_values,
        }

    def check_long_entry_conditions(
        self,
        df_analysis: pd.DataFrame,
        df_1m: pd.DataFrame,
        trend_analysis: Dict[str, any],  # pyright: ignore[reportGeneralTypeIssues]
        current_price: float,
        symbol: str,
    ) -> Dict[str, any]:  # pyright: ignore[reportGeneralTypeIssues]
        """
        Check all LONG entry conditions for trend + momentum + support/resistance strategy.

        LONG ENTRY CONDITIONS:
        1. Price above EMA ribbon and VWAP
        2. RSI < 65 (not overbought)
        3. Small pullback to EMA9/21 support
        4. Confirm candle closes bullish
        5. Optional: Volume spike > 1.5x average

        Args:
            df_analysis: Analysis timeframe candles
            df_1m: 1-minute candles for confirmation
            trend_analysis: Trend and momentum analysis results
            current_price: Current market price
            symbol: Trading symbol

        Returns:
            Dict with entry condition analysis
        """
        conditions = {
            "price_above_ema_vwap": False,
            "rsi_not_overbought": False,
            "pullback_to_support": False,
            "bullish_candle": False,
            "volume_spike": False,
            "all_conditions_met": False,
        }

        # 1. Price above EMA ribbon and VWAP
        ema_values = trend_analysis.get("ema_values", {})
        vwap_value = trend_analysis.get("vwap_value")

        if (
            ema_values.get(9)
            and ema_values.get(21)
            and vwap_value
            and current_price > ema_values[9]
            and current_price > ema_values[21]
            and current_price > vwap_value
        ):
            conditions["price_above_ema_vwap"] = True

        # 2. RSI < 65 (not overbought)
        rsi_value = trend_analysis.get("rsi_value")
        if rsi_value and rsi_value < self.rsi_overbought:
            conditions["rsi_not_overbought"] = True

        # 3. Small pullback to EMA9/21 support
        if len(df_1m) >= 3 and ema_values.get(9) and ema_values.get(21):
            recent_low = df_1m["low"].tail(3).min()
            ema_support = min(ema_values[9], ema_values[21])

            # Check if price pulled back to near EMA support
            pullback_threshold = ema_support * (1 + self.pullback_tolerance_pct)
            if recent_low <= pullback_threshold:
                conditions["pullback_to_support"] = True

        # 4. Confirm candle closes bullish
        if len(df_1m) >= 1:
            latest_candle = df_1m.iloc[-1]
            if latest_candle["close"] > latest_candle["open"]:
                conditions["bullish_candle"] = True

        # 5. Optional: Volume spike > 1.5x average
        if len(df_1m) >= 10:
            avg_volume = df_1m["volume"].tail(10).mean()
            latest_volume = df_1m.iloc[-1]["volume"]
            if latest_volume > avg_volume * self.volume_spike_multiplier:
                conditions["volume_spike"] = True

        # All required conditions met (volume spike is optional)
        required_conditions = [
            "price_above_ema_vwap",
            "rsi_not_overbought",
            "pullback_to_support",
            "bullish_candle",
        ]
        conditions["all_conditions_met"] = all(
            conditions[cond] for cond in required_conditions
        )

        return conditions

    def check_short_entry_conditions(
        self,
        df_analysis: pd.DataFrame,
        df_1m: pd.DataFrame,
        trend_analysis: Dict[str, any],  # pyright: ignore[reportGeneralTypeIssues]
        current_price: float,
        symbol: str,
    ) -> Dict[str, any]:  # pyright: ignore[reportGeneralTypeIssues]
        """
        Check all SHORT entry conditions for trend + momentum + support/resistance strategy.

        SHORT ENTRY CONDITIONS:
        1. Price below EMA ribbon and VWAP
        2. RSI > 35 (not oversold)
        3. Small pullback to EMA9/21 resistance
        4. Confirm candle closes bearish
        5. Optional: Volume spike > 1.5x average

        Args:
            df_analysis: Analysis timeframe candles
            df_1m: 1-minute candles for confirmation
            trend_analysis: Trend and momentum analysis results
            current_price: Current market price
            symbol: Trading symbol

        Returns:
            Dict with entry condition analysis
        """
        conditions = {
            "price_below_ema_vwap": False,
            "rsi_not_oversold": False,
            "pullback_to_resistance": False,
            "bearish_candle": False,
            "volume_spike": False,
            "all_conditions_met": False,
        }

        # 1. Price below EMA ribbon and VWAP
        ema_values = trend_analysis.get("ema_values", {})
        vwap_value = trend_analysis.get("vwap_value")

        if (
            ema_values.get(9)
            and ema_values.get(21)
            and vwap_value
            and current_price < ema_values[9]
            and current_price < ema_values[21]
            and current_price < vwap_value
        ):
            conditions["price_below_ema_vwap"] = True

        # 2. RSI > 35 (not oversold)
        rsi_value = trend_analysis.get("rsi_value")
        if rsi_value and rsi_value > self.rsi_oversold:
            conditions["rsi_not_oversold"] = True

        # 3. Small pullback to EMA9/21 resistance
        if len(df_1m) >= 3 and ema_values.get(9) and ema_values.get(21):
            recent_high = df_1m["high"].tail(3).max()
            ema_resistance = max(ema_values[9], ema_values[21])

            # Check if price pulled back to near EMA resistance
            pullback_threshold = ema_resistance * (1 - self.pullback_tolerance_pct)
            if recent_high >= pullback_threshold:
                conditions["pullback_to_resistance"] = True

        # 4. Confirm candle closes bearish
        if len(df_1m) >= 1:
            latest_candle = df_1m.iloc[-1]
            if latest_candle["close"] < latest_candle["open"]:
                conditions["bearish_candle"] = True

        # 5. Optional: Volume spike > 1.5x average
        if len(df_1m) >= 10:
            avg_volume = df_1m["volume"].tail(10).mean()
            latest_volume = df_1m.iloc[-1]["volume"]
            if latest_volume > avg_volume * self.volume_spike_multiplier:
                conditions["volume_spike"] = True

        # All required conditions met (volume spike is optional)
        required_conditions = [
            "price_below_ema_vwap",
            "rsi_not_oversold",
            "pullback_to_resistance",
            "bearish_candle",
        ]
        conditions["all_conditions_met"] = all(
            conditions[cond] for cond in required_conditions
        )

        return conditions

    def calculate_stop_loss_take_profit(
        self,
        entry_price: float,
        direction: str,
        df_analysis: pd.DataFrame,
    ) -> Dict[str, float]:
        """
        Calculate dynamic stop loss and take profit using ATR.

        Args:
            entry_price: Entry price
            direction: 'long' or 'short'
            df_analysis: Analysis timeframe candles for ATR calculation

        Returns:
            Dict with stop_loss and take_profit prices
        """
        # Calculate ATR for dynamic sizing
        atr_value = self.atr.calculate(df_analysis)
        if not atr_value:
            # Fallback to percentage-based
            atr_value = entry_price * 0.005  # 0.5% fallback

        if direction == "long":
            stop_loss = entry_price - (atr_value * self.stop_loss_atr_multiplier)
            take_profit = entry_price + (atr_value * self.take_profit_atr_multiplier)
        else:  # short
            stop_loss = entry_price + (atr_value * self.stop_loss_atr_multiplier)
            take_profit = entry_price - (atr_value * self.take_profit_atr_multiplier)

        return {
            "stop_loss": stop_loss,
            "take_profit": take_profit,
            "atr_value": atr_value,
        }

    async def generate_signal(
        self,
        symbol: str,
        df_analysis: pd.DataFrame,
        df_1m: pd.DataFrame,
        df_profile: Optional[pd.DataFrame] = None,
        timestamp: Optional[datetime] = None,
    ) -> Optional[Dict[str, any]]:  # pyright: ignore[reportGeneralTypeIssues]
        """
        Generate trading signal using trend + momentum + support/resistance breakout strategy.

        Args:
            symbol: Trading symbol
            df_analysis: Analysis timeframe candles (5m)
            df_1m: 1-minute candles for confirmation
            df_profile: Optional profile timeframe candles
            timestamp: Optional datetime for backtesting

        Returns:
            Signal dict or None
        """
        if not self.enabled:
            return None

        # Check minimum liquidity requirements
        liquidity_ok = await self._check_minimum_liquidity(symbol)
        if not liquidity_ok:
            self.logger.debug(f"[{symbol}] ❌ Insufficient liquidity for scalping")
            return None

        # Check session
        if not self._is_valid_session(timestamp):
            self.logger.debug(f"[{symbol}] Outside trading session")
            return None

        # Get current price
        from ..core.price_cache import get_price_cache

        price_cache = get_price_cache()
        current_price = await price_cache.get_price(symbol)

        if current_price is None:
            self.logger.debug(f"[{symbol}] No current price available")
            return None

        # Analyze trend and momentum
        trend_analysis = self.analyze_trend_and_momentum(df_analysis, symbol)

        if not trend_analysis["ema_alignment"]:
            self.logger.debug(f"[{symbol}] ❌ EMA not aligned - no clear trend")
            return None

        # Check for long entry
        if trend_analysis["trend_direction"] == "bullish":
            long_conditions = self.check_long_entry_conditions(
                df_analysis, df_1m, trend_analysis, current_price, symbol
            )

            if long_conditions["all_conditions_met"]:
                # Calculate SL/TP
                sl_tp = self.calculate_stop_loss_take_profit(
                    current_price, "long", df_analysis
                )

                signal_data = {
                    "symbol": symbol,
                    "side": "long",
                    "entry_price": current_price,
                    "stop_loss": sl_tp["stop_loss"],
                    "take_profit": sl_tp["take_profit"],
                    "confidence": 0.8,
                    "reason": "EMA bullish alignment + momentum + support pullback",
                    "trend_analysis": trend_analysis,
                    "entry_conditions": long_conditions,
                    "signal_type": "trend_momentum_breakout",
                    "timestamp": datetime.now(timezone.utc),
                }

                self.logger.info(
                    f"[{symbol}] 🎯 LONG SIGNAL: EMA alignment + RSI {trend_analysis['rsi_value']:.1f} + pullback @ {current_price:.4f}"
                )
                return signal_data

        # Check for short entry
        elif trend_analysis["trend_direction"] == "bearish":
            short_conditions = self.check_short_entry_conditions(
                df_analysis, df_1m, trend_analysis, current_price, symbol
            )

            if short_conditions["all_conditions_met"]:
                # Calculate SL/TP
                sl_tp = self.calculate_stop_loss_take_profit(
                    current_price, "short", df_analysis
                )

                signal_data = {
                    "symbol": symbol,
                    "side": "short",
                    "entry_price": current_price,
                    "stop_loss": sl_tp["stop_loss"],
                    "take_profit": sl_tp["take_profit"],
                    "confidence": 0.8,
                    "reason": "EMA bearish alignment + momentum + resistance pullback",
                    "trend_analysis": trend_analysis,
                    "entry_conditions": short_conditions,
                    "signal_type": "trend_momentum_breakout",
                    "timestamp": datetime.now(timezone.utc),
                }

                self.logger.info(
                    f"[{symbol}] 🎯 SHORT SIGNAL: EMA alignment + RSI {trend_analysis['rsi_value']:.1f} + pullback @ {current_price:.4f}"
                )
                return signal_data

        # No signal generated
        trend_dir = trend_analysis["trend_direction"]
        self.logger.debug(
            f"[{symbol}] No signal - Trend: {trend_dir}, RSI: {trend_analysis['rsi_value']:.1f}"
        )
        return None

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
import numpy as np
from typing import Dict, List, Optional, Tuple
from datetime import datetime, time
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

        # Timeframe config
        self.analysis_timeframe = strategy_config.get("analysis_timeframe", "5m")  # For breakout detection
        self.execution_timeframe = strategy_config.get("execution_timeframe", "1m")  # For entry timing
        self.profile_timeframe = strategy_config.get("profile_timeframe", "5m")  # For volume profile computation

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
        self.new_york_open = time(13, 30)  # 9:30 AM EST = 1:30 PM UTC
        self.new_york_close = time(20, 0)  # 4:00 PM EST = 8:00 PM UTC
        self.london_open = time(8, 0)  # 8:00 AM GMT = 8:00 AM UTC
        self.london_close = time(16, 30)  # 4:30 PM GMT = 4:30 PM UTC

    def _get_current_session(self) -> str:
        """Determine current trading session."""
        now = datetime.utcnow().time()

        if self.new_york_open <= now <= self.new_york_close:
            return "new_york"
        elif self.london_open <= now <= self.london_close:
            return "london"
        else:
            return "off_hours"

    def _is_valid_session(self) -> bool:
        """Check if current time is within valid trading session."""
        session = self._get_current_session()
        return session in ["new_york", "london"]

    def analyze_market_state(
        self, df_5m: pd.DataFrame, df_1m: pd.DataFrame, df_profile: Optional[pd.DataFrame] = None
    ) -> Dict[str, any]:  # pyright: ignore[reportGeneralTypeIssues]
        """
        Analyze market state: balanced vs imbalanced (out of balance).
        
        Args:
            df_5m: 5-minute candles for analysis
            df_1m: 1-minute candles for execution
            df_profile: Optional profile timeframe candles (if None, uses df_5m)
            
        Returns:
            Dict with market state analysis
        """
        if len(df_5m) < 50 or len(df_1m) < 20:
            return {
                "is_imbalanced": False,
                "direction": None,
                "confidence": 0.0,
            }

        # Use profile timeframe dataframe if provided, otherwise use df_5m
        profile_df = df_profile if df_profile is not None else df_5m
        
        if len(profile_df) < 50:
            return {
                "is_imbalanced": False,
                "direction": None,
                "confidence": 0.0,
            }

        # Compute volume profile using configured timeframe
        profile = self.volume_profile.compute(profile_df)
        if not profile:
            return {
                "is_imbalanced": False,
                "direction": None,
                "confidence": 0.0,
            }

        # Check if price is out of balance (outside value area)
        # Use current price from profile timeframe for consistency
        current_price = profile_df.iloc[-1]["close"]
        is_out_of_balance = self.volume_profile.is_out_of_balance(
            current_price, profile, buffer=0.002
        )  # 0.2% buffer

        # Get direction bias
        direction = self.volume_profile.bias_direction(current_price, profile)

        # Check order flow imbalance (use profile timeframe for consistency)
        imbalance = self.order_flow.detect_imbalance(profile_df, lookback=50)

        # Combine signals
        is_imbalanced = is_out_of_balance or imbalance["is_imbalanced"]
        if not direction and imbalance["direction"]:
            direction = imbalance["direction"]

        # Calculate confidence
        confidence = 0.0
        if is_imbalanced:
            confidence = 0.5  # Base confidence
            if is_out_of_balance:
                confidence += 0.2
            if imbalance["is_imbalanced"]:
                confidence += imbalance["strength"] * 0.3

        return {
            "is_imbalanced": is_imbalanced,
            "direction": direction,
            "confidence": min(confidence, 1.0),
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

            # Take profit: Previous POC or value area high
            take_profit = poc if poc > entry_price else val_high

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

            # Take profit: Previous POC or value area low
            take_profit = poc if poc < entry_price else val_low

        return {
            "entry_price": entry_price,
            "stop_loss": stop_loss,
            "take_profit": take_profit,
            "lvns": lvns,
            "poc": poc,
            "value_area": (val_low, val_high),
        }

    def detect_breakout(
        self, df_5m: pd.DataFrame, direction: str
    ) -> Dict[str, any]:  # pyright: ignore[reportGeneralTypeIssues]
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
            if (
                candle_size > avg_candle_size * 1.5
                and latest["close"] > latest["open"]
                and latest["volume"] > recent["volume"].mean() * 1.5
            ):
                has_breakout = True
                breakout_price = latest["close"]
                confidence = min(
                    (candle_size / avg_candle_size) * 0.3
                    + (latest["volume"] / recent["volume"].mean()) * 0.2,
                    1.0,
                )

        elif direction == "short":
            # Short breakout: strong bearish candle
            candle_size = latest["open"] - latest["close"]
            if (
                candle_size > avg_candle_size * 1.5
                and latest["close"] < latest["open"]
                and latest["volume"] > recent["volume"].mean() * 1.5
            ):
                has_breakout = True
                breakout_price = latest["close"]
                confidence = min(
                    (candle_size / avg_candle_size) * 0.3
                    + (latest["volume"] / recent["volume"].mean()) * 0.2,
                    1.0,
                )

        return {
            "has_breakout": has_breakout,
            "breakout_price": breakout_price,
            "confidence": confidence,
        }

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
        aggression = self.order_flow.detect_aggression(df_1m, session=session, lookback=10)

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
    ) -> Optional[Dict[str, any]]:  # pyright: ignore[reportGeneralTypeIssues]
        """
        Generate trading signal based on aggressive scalping strategy.
        
        Args:
            symbol: Trading symbol
            df_5m: 5-minute candles for analysis
            df_1m: 1-minute candles for execution
            df_profile: Optional profile timeframe candles (if None, uses df_5m)
            
        Returns:
            Signal dict with entry details or None
        """
        if not self.enabled:
            return None

        # Check session
        if not self._is_valid_session():
            self.logger.debug(f"[{symbol}] Outside trading session")
            return None

        session = self._get_current_session()

        # Step 1: Analyze market state
        market_state = self.analyze_market_state(df_5m, df_1m, df_profile)

        if not market_state["is_imbalanced"]:
            self.logger.debug(
                f"[{symbol}] Market is balanced, waiting for imbalance. Confidence: {market_state['confidence']:.2f}"
            )
            return None

        direction = market_state["direction"]
        if not direction:
            self.logger.debug(f"[{symbol}] No clear direction")
            return None

        # Step 2: Find entry location
        location = self.find_entry_location(df_5m, direction, market_state["profile"], df_profile)

        if not location["entry_price"]:
            self.logger.debug(f"[{symbol}] No valid entry location found")
            return None

        # Step 3: Detect breakout on 5min
        breakout = self.detect_breakout(df_5m, direction)

        if not breakout["has_breakout"]:
            self.logger.debug(f"[{symbol}] No breakout detected on 5min")
            return None

        # Step 4: Check aggression trigger on 1min
        trigger = self.check_aggression_trigger(df_1m, direction, session)

        if not trigger["has_trigger"]:
            self.logger.debug(f"[{symbol}] No aggression trigger on 1min")
            return None

        # Calculate final confidence
        final_confidence = (
            market_state["confidence"] * 0.3
            + breakout["confidence"] * 0.3
            + trigger["confidence"] * 0.4
        )

        if final_confidence < self.min_confidence:
            self.logger.debug(
                f"[{symbol}] Confidence {final_confidence:.2f} below minimum {self.min_confidence}"
            )
            return None

        # Use trigger price as entry (more accurate for 1min execution)
        entry_price = trigger["trigger_price"] or location["entry_price"]
        stop_loss = location["stop_loss"]
        take_profit = location["take_profit"]

        # Adjust stop loss based on aggression level
        if trigger["aggression"]["big_orders"]:
            last_order = trigger["aggression"]["big_orders"][-1]
            if direction == "long":
                # Stop loss below the big sell order
                if last_order["side"] == "sell":
                    stop_loss = min(stop_loss, last_order["price"] * 0.998)
            else:  # short
                # Stop loss above the big buy order
                if last_order["side"] == "buy":
                    stop_loss = max(stop_loss, last_order["price"] * 1.002)

        self.logger.info(
            f"[{symbol}] ✅ Signal generated: {direction.upper()} @ {entry_price:.4f} "
            f"SL={stop_loss:.4f} TP={take_profit:.4f} Confidence={final_confidence:.2f}"
        )

        return {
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
        }


"""Order flow and aggression detection for scalping strategy."""

import pandas as pd
from typing import Dict, List, Optional
import logging


class OrderFlowAnalyzer:
    """
    Analyzes order flow to detect aggression (big orders) and market imbalance.

    Based on Fabio Valentino's aggressive 5-minute scalping strategy:
    - Detects big orders (20-30 contracts for London, 30+ for New York)
    - Identifies market aggression and imbalance
    - Helps determine entry triggers
    """

    def __init__(
        self,
        london_filter: int = 20,
        new_york_filter: int = 30,
        logger: Optional[logging.Logger] = None,
    ):
        """
        Args:
            london_filter: Minimum contract size for London session (default 20)
            new_york_filter: Minimum contract size for New York session (default 30)
            logger: Optional logger instance
        """
        self.london_filter = london_filter
        self.new_york_filter = new_york_filter
        self.logger = logger or logging.getLogger(__name__)

    def detect_aggression(
        self,
        df: pd.DataFrame,
        session: str = "new_york",
        lookback: int = 20,
    ) -> Dict[str, any]:  # pyright: ignore[reportGeneralTypeIssues]
        """
        Detect aggression (big orders) in recent candles.

        Since we don't have actual order flow data, we approximate using:
        - Large volume spikes (session-specific thresholds)
        - Strong price movements with volume
        - Volume-price divergence analysis

        Session-specific thresholds:
        - London: Uses london_filter (default 15) = 1.5x average volume
        - New York: Uses new_york_filter (default 25) = 2.5x average volume
        
        New York session requires larger volume spikes (stricter) than London.

        Args:
            df: DataFrame with OHLCV data
            session: Trading session ('london' or 'new_york')
            lookback: Number of candles to analyze

        Returns:
            Dict with aggression signals and detected big orders
        """
        if len(df) < lookback:
            return {
                "has_aggression": False,
                "buy_aggression": False,
                "sell_aggression": False,
                "aggression_level": 0,
                "big_orders": [],
            }

        # Use recent candles
        recent_df = df.tail(lookback).copy()

        # Calculate volume metrics
        avg_volume = recent_df["volume"].mean()
        
        # Use session-specific filter to determine volume threshold
        # London filter (15) = more lenient, New York filter (25) = stricter
        # Convert filter values to volume multipliers (normalized to base of 20 = 2.0x)
        if session == "london":
            filter_value = self.london_filter
        elif session == "new_york":
            filter_value = self.new_york_filter
        else:
            # Default to New York if unknown session
            filter_value = self.new_york_filter
        
        # Calculate multiplier: filter_value / 20 * 2.0
        # London (15): 15/20 * 2.0 = 1.5x avg_volume (more lenient)
        # New York (25): 25/20 * 2.0 = 2.5x avg_volume (stricter)
        volume_multiplier = (filter_value / 20.0) * 2.0
        volume_threshold = avg_volume * volume_multiplier
        
        if self.logger:
            self.logger.debug(
                f"[ORDER_FLOW] Session: {session}, Filter: {filter_value}, "
                f"Volume threshold: {volume_multiplier:.2f}x avg ({volume_threshold:.2f})"
            )

        # Calculate price movement strength
        recent_df["price_change"] = abs(recent_df["close"] - recent_df["open"])
        recent_df["price_change_pct"] = (
            recent_df["price_change"] / recent_df["open"] * 100
        )
        recent_df["volume_price_ratio"] = recent_df["volume"] / (
            recent_df["price_change"] + 0.0001
        )

        # Detect big orders (aggression)
        big_orders = []
        buy_aggression_count = 0
        sell_aggression_count = 0

        for idx, row in recent_df.iterrows():
            # Check if volume spike indicates big order
            is_big_order = row["volume"] >= volume_threshold

            if is_big_order:
                # Determine direction based on candle
                if row["close"] > row["open"]:
                    # Bullish candle with big volume = buy aggression
                    buy_aggression_count += 1
                    big_orders.append(
                        {
                            "timestamp": idx,
                            "price": row["close"],
                            "volume": row["volume"],
                            "side": "buy",
                            "strength": min(row["volume"] / avg_volume, 5.0),
                        }
                    )
                elif row["close"] < row["open"]:
                    # Bearish candle with big volume = sell aggression
                    sell_aggression_count += 1
                    big_orders.append(
                        {
                            "timestamp": idx,
                            "price": row["close"],
                            "volume": row["volume"],
                            "side": "sell",
                            "strength": min(row["volume"] / avg_volume, 5.0),
                        }
                    )

        # Determine overall aggression
        has_aggression = len(big_orders) > 0
        buy_aggression = buy_aggression_count > sell_aggression_count
        sell_aggression = sell_aggression_count > buy_aggression_count

        # Calculate aggression level (0-100)
        aggression_level = min(
            (len(big_orders) / lookback) * 100, 100
        )  # Percentage of candles with big orders

        return {
            "has_aggression": has_aggression,
            "buy_aggression": buy_aggression,
            "sell_aggression": sell_aggression,
            "aggression_level": aggression_level,
            "big_orders": big_orders[-5:],  # Last 5 big orders
            "buy_count": buy_aggression_count,
            "sell_count": sell_aggression_count,
        }

    def detect_imbalance(self, df: pd.DataFrame, lookback: int = 50) -> Dict[str, any]:  # pyright: ignore[reportGeneralTypeIssues]
        """
        Detect market imbalance (out of balance condition).

        Market is imbalanced when:
        - Price moves strongly in one direction
        - Volume supports the move
        - Price is outside value area

        Args:
            df: DataFrame with OHLCV data
            lookback: Number of candles to analyze

        Returns:
            Dict with imbalance detection results
        """
        if len(df) < lookback:
            return {
                "is_imbalanced": False,
                "direction": None,
                "strength": 0.0,
            }

        recent_df = df.tail(lookback).copy()

        # Calculate price movement
        start_price = recent_df.iloc[0]["close"]
        end_price = recent_df.iloc[-1]["close"]
        price_change_pct = ((end_price - start_price) / start_price) * 100

        # Calculate volume-weighted price movement
        recent_df["weighted_move"] = (
            (recent_df["close"] - recent_df["open"])
            * recent_df["volume"]
            / recent_df["volume"].sum()
        )

        # Determine imbalance
        is_imbalanced = abs(price_change_pct) > 0.5  # More than 0.5% move
        direction = None
        strength = 0.0

        if is_imbalanced:
            # For scalping: Counter-trend signals
            if price_change_pct > 0:
                direction = "short"  # Price went up strongly - sell the strength
                strength = min(abs(price_change_pct) / 2.0, 1.0)  # Normalize to 0-1
            else:
                direction = "long"  # Price went down strongly - buy the weakness
                strength = min(abs(price_change_pct) / 2.0, 1.0)

        return {
            "is_imbalanced": is_imbalanced,
            "direction": direction,
            "strength": strength,
            "price_change_pct": price_change_pct,
        }

    def find_swing_points(
        self, df: pd.DataFrame, lookback: int = 20
    ) -> Dict[str, List[float]]:
        """
        Find swing highs and lows (potential entry locations).

        Args:
            df: DataFrame with OHLCV data
            lookback: Number of candles to analyze

        Returns:
            Dict with swing highs and lows
        """
        if len(df) < lookback * 2:
            return {"swing_highs": [], "swing_lows": []}

        recent_df = df.tail(lookback * 2).copy()

        swing_highs = []
        swing_lows = []

        # Simple swing detection: local maxima and minima
        for i in range(lookback, len(recent_df) - lookback):
            window_high = recent_df.iloc[i - lookback : i + lookback]["high"].max()
            window_low = recent_df.iloc[i - lookback : i + lookback]["low"].min()

            current_high = recent_df.iloc[i]["high"]
            current_low = recent_df.iloc[i]["low"]

            if current_high >= window_high * 0.99:  # Within 1% of max
                swing_highs.append(float(current_high))

            if current_low <= window_low * 1.01:  # Within 1% of min
                swing_lows.append(float(current_low))

        return {
            "swing_highs": list(set(swing_highs)),
            "swing_lows": list(set(swing_lows)),
        }

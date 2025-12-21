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

    def detect_aggression_with_order_book(
        self,
        order_book: Dict[str, List[List[float]]],
        session: str = "new_york",
        min_order_size: Optional[float] = None,
    ) -> Dict[str, any]:  # pyright: ignore[reportGeneralTypeIssues]
        """
        Detect real aggression from order book data (when available).

        Args:
            order_book: Real order book {'bids': [[price, size], ...], 'asks': [[price, size], ...]}
            session: Trading session for thresholds
            min_order_size: Minimum order size to consider (overrides session defaults)

        Returns:
            Dict with real order flow analysis
        """
        if not order_book or "bids" not in order_book or "asks" not in order_book:
            return {
                "has_aggression": False,
                "buy_aggression": False,
                "sell_aggression": False,
                "aggression_level": 0,
                "big_orders": [],
                "buy_count": 0,
                "sell_count": 0,
                "order_book_imbalance": 0,
            }

        # Use session-specific or provided minimum order size
        if min_order_size is None:
            min_order_size = (
                self.london_filter if session == "london" else self.new_york_filter
            )

        bids = order_book["bids"]  # [[price, size], ...]
        asks = order_book["asks"]  # [[price, size], ...]

        # Calculate total bid/ask volume at top levels
        bid_volume = sum(size for _, size in bids[:5])  # Top 5 bid levels
        ask_volume = sum(size for _, size in asks[:5])  # Top 5 ask levels

        # Order book imbalance (-1 to 1, positive = more buying pressure)
        total_volume = bid_volume + ask_volume
        order_book_imbalance = (
            (bid_volume - ask_volume) / total_volume if total_volume > 0 else 0
        )

        # Detect large orders (real aggression)
        big_orders = []
        buy_big_orders = 0
        sell_big_orders = 0

        # Check large bids (potential buy aggression)
        for price, size in bids[:10]:  # Top 10 levels
            if size >= min_order_size:
                big_orders.append(
                    {
                        "price": price,
                        "size": size,
                        "side": "buy",
                        "strength": min(size / min_order_size, 5.0),
                    }
                )
                buy_big_orders += 1

        # Check large asks (potential sell aggression)
        for price, size in asks[:10]:  # Top 10 levels
            if size >= min_order_size:
                big_orders.append(
                    {
                        "price": price,
                        "size": size,
                        "side": "sell",
                        "strength": min(size / min_order_size, 5.0),
                    }
                )
                sell_big_orders += 1

        # Determine overall aggression
        has_aggression = len(big_orders) > 0
        buy_aggression = buy_big_orders > sell_big_orders
        sell_aggression = sell_big_orders > buy_big_orders

        # Calculate aggression level
        aggression_level = min(len(big_orders) * 10, 100)  # Scale to 0-100

        return {
            "has_aggression": has_aggression,
            "buy_aggression": buy_aggression,
            "sell_aggression": sell_aggression,
            "aggression_level": aggression_level,
            "big_orders": big_orders[:5],  # Top 5 biggest orders
            "buy_count": buy_big_orders,
            "sell_count": sell_big_orders,
            "order_book_imbalance": order_book_imbalance,
            "bid_volume_top5": bid_volume,
            "ask_volume_top5": ask_volume,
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

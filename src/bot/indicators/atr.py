"""
ATR (Average True Range) Indicator
"""

import pandas as pd
from typing import Optional


class ATR:
    """Average True Range indicator for volatility measurement."""

    def __init__(self, config: dict):
        """Initialize ATR indicator."""
        self.config = config
        self.period = 14  # Standard ATR period

    def get_atr_percentage(self, df: pd.DataFrame, symbol: str = "") -> Optional[float]:
        """
        Calculate ATR as percentage of current price.

        Args:
            df: DataFrame with OHLC data
            symbol: Symbol name for logging

        Returns:
            ATR as percentage (0.01 = 1%) or None if insufficient data
        """
        if df is None or len(df) < self.period + 1:
            return None

        try:
            # Calculate True Range
            high = df["high"]
            low = df["low"]
            close = df["close"].shift(1)  # Previous close

            # True Range = max(high - low, |high - prev_close|, |low - prev_close|)
            tr1 = high - low
            tr2 = (high - close).abs()
            tr3 = (low - close).abs()

            true_range = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)

            # Calculate ATR (simple moving average of True Range)
            atr = true_range.rolling(window=self.period).mean()

            # Get latest ATR value
            latest_atr = atr.iloc[-1]  # pyright: ignore[reportAttributeAccessIssue]
            current_price = df["close"].iloc[-1]

            if pd.isna(latest_atr) or pd.isna(current_price) or current_price == 0:
                return None

            # Return ATR as percentage of current price
            return latest_atr / current_price

        except Exception as e:
            print(f"Error calculating ATR: {e}")
            return None

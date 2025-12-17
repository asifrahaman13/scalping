import pandas as pd
import numpy as np
from typing import Optional


class ATR:
    """ATR indicator for measuring volatility."""

    def __init__(self, config: dict):
        self.config = config.get("indicators", {}).get("atr", {})
        self.period = self.config.get("period", 14)

    def calculate_series(self, df: pd.DataFrame) -> Optional[pd.Series]:
        """
        Calculate full ATR series (Average True Range).

        Args:
            df: DataFrame with OHLCV data

        Returns:
            ATR series or None
        """
        if len(df) < self.period + 1:
            return None

        # Calculate True Range
        high_low = df["high"] - df["low"]
        high_close = np.abs(df["high"] - df["close"].shift())
        low_close = np.abs(df["low"] - df["close"].shift())

        ranges = pd.concat([high_low, high_close, low_close], axis=1)
        true_range = np.max(ranges, axis=1)

        # Calculate ATR as SMA of True Range
        atr = true_range.rolling(window=self.period).mean()
        return atr

    def calculate(self, df: pd.DataFrame) -> Optional[float]:
        """
        Calculate latest ATR (Average True Range) value.

        Args:
            df: DataFrame with OHLCV data

        Returns:
            Current ATR value or None
        """
        atr_series = self.calculate_series(df)
        if atr_series is None or atr_series.empty:
            return None

        # Return latest ATR value
        latest_atr = atr_series.iloc[-1]

        if pd.isna(latest_atr):
            return None

        return float(latest_atr)

    def get_atr_percentage(self, df: pd.DataFrame, price: float) -> Optional[float]:
        """
        Get ATR as percentage of price.

        Returns:
            ATR as percentage (e.g., 0.01 for 1%)
        """
        atr = self.calculate(df)
        if atr is None or price == 0:
            return None
        return atr / price

    def get_recent_average(self, df: pd.DataFrame, lookback: int) -> Optional[float]:
        """
        Get recent average ATR over a specified lookback.
        """
        atr_series = self.calculate_series(df)
        if atr_series is None or atr_series.empty:
            return None

        recent = atr_series.tail(lookback).dropna()
        if recent.empty:
            return None
        return float(recent.mean())

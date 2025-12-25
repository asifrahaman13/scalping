import pandas as pd
from typing import Optional


class VWAP:
    """VWAP (Volume Weighted Average Price) indicator."""

    def __init__(self):
        """Initialize VWAP calculator."""
        pass

    def calculate_series(self, df: pd.DataFrame) -> Optional[pd.Series]:
        """
        Calculate full VWAP series.

        VWAP is calculated cumulatively from the start of the dataset.

        Args:
            df: DataFrame with OHLCV data (must have 'high', 'low', 'close', 'volume' columns)

        Returns:
            VWAP series or None
        """
        if len(df) < 1:
            return None

        # VWAP = cumulative(price * volume) / cumulative(volume)
        # Using typical price: (high + low + close) / 3
        typical_price = (df["high"] + df["low"] + df["close"]) / 3
        price_volume = typical_price * df["volume"]

        cumulative_price_volume = price_volume.cumsum()
        cumulative_volume = df["volume"].cumsum()

        vwap = cumulative_price_volume / cumulative_volume
        return vwap

    def calculate(self, df: pd.DataFrame) -> Optional[float]:
        """
        Calculate latest VWAP value.

        Args:
            df: DataFrame with price data

        Returns:
            Latest VWAP value or None
        """
        vwap_series = self.calculate_series(df)
        if vwap_series is None or vwap_series.empty:
            return None

        latest_vwap = vwap_series.iloc[-1]
        if pd.isna(latest_vwap):
            return None

        return float(latest_vwap)

    def get_daily_vwap(self, df: pd.DataFrame) -> Optional[float]:
        """
        Get VWAP value (same as calculate method, included for clarity).

        Args:
            df: DataFrame with price data for the day

        Returns:
            Current daily VWAP value
        """
        return self.calculate(df)

    def is_price_above_vwap(self, current_price: float, vwap_value: float) -> bool:
        """
        Check if current price is above VWAP.

        Args:
            current_price: Current market price
            vwap_value: VWAP value

        Returns:
            True if price > VWAP
        """
        return current_price > vwap_value

    def is_price_below_vwap(self, current_price: float, vwap_value: float) -> bool:
        """
        Check if current price is below VWAP.

        Args:
            current_price: Current market price
            vwap_value: VWAP value

        Returns:
            True if price < VWAP
        """
        return current_price < vwap_value

    def get_vwap_distance_pct(self, current_price: float, vwap_value: float) -> float:
        """
        Get percentage distance from VWAP.

        Args:
            current_price: Current market price
            vwap_value: VWAP value

        Returns:
            Percentage distance (positive = above VWAP, negative = below VWAP)
        """
        if vwap_value == 0:
            return 0.0

        return ((current_price - vwap_value) / vwap_value) * 100

import pandas as pd
from typing import Dict, Optional, List


class EMA:
    """EMA (Exponential Moving Average) indicator."""

    def __init__(self, periods: List[int]):
        """
        Initialize EMA calculator with multiple periods.

        Args:
            periods: List of EMA periods (e.g., [9, 21, 50, 100])
        """
        self.periods = periods

    def calculate_series(self, df: pd.DataFrame) -> Dict[int, pd.Series]:
        """
        Calculate EMA series for all periods.

        Args:
            df: DataFrame with price data (must have 'close' column)

        Returns:
            Dictionary mapping period to EMA series
        """
        if len(df) < max(self.periods):
            return {}

        emas = {}
        for period in self.periods:
            ema = df["close"].ewm(span=period, adjust=False).mean()
            emas[period] = ema

        return emas

    def calculate(self, df: pd.DataFrame) -> Dict[int, float]:
        """
        Calculate latest EMA values for all periods.

        Args:
            df: DataFrame with price data

        Returns:
            Dictionary mapping period to latest EMA value
        """
        ema_series = self.calculate_series(df)
        latest_emas = {}

        for period, series in ema_series.items():
            if not series.empty:
                latest_emas[period] = float(series.iloc[-1])

        return latest_emas

    def is_bullish_alignment(self, ema_values: Dict[int, float]) -> bool:
        """
        Check if EMAs are in bullish alignment (9 > 21 > 50 > 100).

        Args:
            ema_values: Dictionary of EMA values by period

        Returns:
            True if bullish alignment
        """
        required_periods = [9, 21, 50, 100]
        for period in required_periods:
            if period not in ema_values:
                return False

        return ema_values[9] > ema_values[21] > ema_values[50] > ema_values[100]

    def is_bearish_alignment(self, ema_values: Dict[int, float]) -> bool:
        """
        Check if EMAs are in bearish alignment (9 < 21 < 50 < 100).

        Args:
            ema_values: Dictionary of EMA values by period

        Returns:
            True if bearish alignment
        """
        required_periods = [9, 21, 50, 100]
        for period in required_periods:
            if period not in ema_values:
                return False

        return ema_values[9] < ema_values[21] < ema_values[50] < ema_values[100]

    def get_trend_direction(self, ema_values: Dict[int, float]) -> Optional[str]:
        """
        Get trend direction based on EMA alignment.

        Args:
            ema_values: Dictionary of EMA values by period

        Returns:
            'bullish', 'bearish', or None
        """
        if self.is_bullish_alignment(ema_values):
            return "bullish"
        elif self.is_bearish_alignment(ema_values):
            return "bearish"
        else:
            return None

import pandas as pd
from typing import Optional


class RSI:
    """RSI (Relative Strength Index) indicator."""

    def __init__(self, period: int = 14):
        """
        Initialize RSI calculator.

        Args:
            period: RSI period (default 14)
        """
        self.period = period

    def calculate_series(self, df: pd.DataFrame) -> Optional[pd.Series]:
        """
        Calculate full RSI series.

        Args:
            df: DataFrame with price data (must have 'close' column)

        Returns:
            RSI series or None
        """
        if len(df) < self.period + 1:
            return None

        # Calculate price changes
        delta = df["close"].diff()

        # Separate gains and losses
        gain = (delta.where(delta > 0, 0)).rolling(window=self.period).mean()
        loss = (-delta.where(delta < 0, 0)).rolling(window=self.period).mean()

        # Calculate RS and RSI
        rs = gain / loss
        rsi = 100 - (100 / (1 + rs))

        # Ensure we return a pandas Series
        return pd.Series(rsi, index=df.index)

    def calculate(self, df: pd.DataFrame) -> Optional[float]:
        """
        Calculate latest RSI value.

        Args:
            df: DataFrame with price data

        Returns:
            Latest RSI value or None
        """
        rsi_series = self.calculate_series(df)
        if rsi_series is None or rsi_series.empty:
            return None

        latest_rsi = rsi_series.iloc[-1]
        if pd.isna(latest_rsi):
            return None

        return float(latest_rsi)

    def is_oversold(self, rsi_value: float, threshold: float = 30) -> bool:
        """
        Check if RSI indicates oversold condition.

        Args:
            rsi_value: RSI value
            threshold: Oversold threshold (default 30)

        Returns:
            True if oversold
        """
        return rsi_value <= threshold

    def is_overbought(self, rsi_value: float, threshold: float = 70) -> bool:
        """
        Check if RSI indicates overbought condition.

        Args:
            rsi_value: RSI value
            threshold: Overbought threshold (default 70)

        Returns:
            True if overbought
        """
        return rsi_value >= threshold

    def is_rising(self, df: pd.DataFrame, lookback: int = 3) -> bool:
        """
        Check if RSI is rising over recent candles.

        Args:
            df: DataFrame with price data
            lookback: Number of candles to check

        Returns:
            True if RSI is rising
        """
        rsi_series = self.calculate_series(df)
        if rsi_series is None or len(rsi_series) < lookback + 1:
            return False

        recent_rsi = rsi_series.tail(lookback + 1).dropna()
        if len(recent_rsi) < lookback + 1:
            return False

        # Check if RSI has been rising
        return recent_rsi.iloc[-1] > recent_rsi.iloc[0]

    def is_falling(self, df: pd.DataFrame, lookback: int = 3) -> bool:
        """
        Check if RSI is falling over recent candles.

        Args:
            df: DataFrame with price data
            lookback: Number of candles to check

        Returns:
            True if RSI is falling
        """
        rsi_series = self.calculate_series(df)
        if rsi_series is None or len(rsi_series) < lookback + 1:
            return False

        recent_rsi = rsi_series.tail(lookback + 1).dropna()
        if len(recent_rsi) < lookback + 1:
            return False

        # Check if RSI has been falling
        return recent_rsi.iloc[-1] < recent_rsi.iloc[0]

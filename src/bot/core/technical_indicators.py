"""
Technical Indicators - Core Component

Provides technical indicator calculations used across
Smart Money Concept services.

Used by:
- Service B (Liquidation Zone Analysis)
- Validation Scripts
"""

import pandas as pd
from typing import List


def calculate_atr(df: pd.DataFrame, period: int = 14) -> float:
    """
    Calculate Average True Range (ATR) for volatility measurement.

    ATR measures market volatility by decomposing the entire range of an asset price
    for that period. It's calculated as the average of the True Range values.

    True Range is the greatest of:
    - Current High - Current Low
    - |Current High - Previous Close|
    - |Current Low - Previous Close|

    Args:
        df: DataFrame with OHLCV data (must have 'high', 'low', 'close' columns)
        period: Number of periods to average (default: 14)

    Returns:
        Average True Range value as float
    """
    if len(df) < period + 1:
        # Fallback: use average of high-low ranges
        ranges: List[float] = []
        for i in range(min(len(df), period)):
            high_low_range = float(df.iloc[i]["high"]) - float(df.iloc[i]["low"])
            ranges.append(high_low_range)
        return sum(ranges) / len(ranges) if ranges else 0.01

    # Calculate True Range for each period
    tr_values: List[float] = []
    for i in range(1, len(df)):
        current_high = float(df.iloc[i]["high"])
        current_low = float(df.iloc[i]["low"])
        prev_close = float(df.iloc[i - 1]["close"])

        tr1 = current_high - current_low
        tr2 = abs(current_high - prev_close)
        tr3 = abs(current_low - prev_close)

        tr = max(tr1, tr2, tr3)
        tr_values.append(tr)

    # Calculate ATR as simple moving average of TR
    if len(tr_values) >= period:
        return sum(tr_values[-period:]) / period
    elif tr_values:
        return sum(tr_values) / len(tr_values)
    else:
        return 0.01


def calculate_volatility_percent(df: pd.DataFrame, period: int = 14) -> float:
    """
    Calculate volatility as a percentage of current price.

    Args:
        df: DataFrame with OHLCV data
        period: Number of periods for ATR calculation (default: 14)

    Returns:
        Volatility as percentage (e.g., 2.5 for 2.5%)
    """
    atr = calculate_atr(df, period)
    current_price = float(df.iloc[-1]["close"])

    if current_price > 0:
        return (atr / current_price) * 100
    else:
        return 0.0

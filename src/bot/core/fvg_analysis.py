"""
Fair Value Gap (FVG) Analysis - Core Component

Provides Fair Value Gap detection for identifying POI zones
in Smart Money Concept analysis.

FVG is a 3-candle structure where a gap exists between candle 1 and candle 3.
These gaps often act as areas where price tends to return (fill the gap).

Used by:
- Service B (Liquidation Zone Analysis)
- Validation Scripts
"""

import pandas as pd
from typing import List, Dict, Any, Optional
import logging


def find_fair_value_gaps(
    df: pd.DataFrame,
    direction: str,
    min_gap_percent: float = 0.0005,
    logger: Optional[logging.Logger] = None,
) -> Optional[List[Dict[str, Any]]]:
    """
    Find Fair Value Gap (FVG) events that create POI zones.

    Algorithm:
    1. For bullish direction: Find bullish candles with significant gaps above previous candle's high
    2. For bearish direction: Find bearish candles with significant gaps below previous candle's low
    3. For ranged direction: Find both bullish and bearish FVGs
    4. These FVG candles become POI zones themselves

    Args:
        df: DataFrame with OHLCV data
        direction: "bullish", "bearish", or "ranged"
        min_gap_percent: Minimum gap size as percentage of price (default: 0.05%)
        logger: Optional logger for debug output

    Returns:
        List of FVG-based POI zone dicts or None if none found
    """
    if len(df) < 3:  # Need at least 3 candles for FVG detection
        return None

    try:
        fvg_zones: List[Dict[str, Any]] = []

        if logger:
            logger.debug(f"Scanning {len(df)} candles for FVG events...")

        # Determine which FVG types to find
        find_bullish = direction in ("bullish", "ranged")
        find_bearish = direction in ("bearish", "ranged")

        for i in range(2, len(df)):  # Start from third candle (need C1, C2, C3)
            c3 = df.iloc[i]  # Current candle
            c1 = df.iloc[i - 2]  # Previous candle (before displacement)

            current_price = float(c3["close"])
            min_gap_threshold = current_price * min_gap_percent

            # Check for bullish FVG
            if find_bullish:
                # Check if C3 is a bullish candle
                if c3["close"] > c3["open"]:
                    # Bullish FVG: C1.low > C3.high (gap exists)
                    gap_size = float(c1["low"]) - float(c3["high"])

                    if gap_size >= min_gap_threshold:
                        fvg_zones.append(
                            {
                                "fvg_type": "bullish",
                                "fvg_candle_idx": i,
                                "gap_size": gap_size,
                                "c1_low": float(c1["low"]),
                                "c3_high": float(c3["high"]),
                                "poi_candle": c3,  # The FVG candle (C3) becomes the POI
                                "zone_type": "support",  # Bullish FVG creates support zones
                            }
                        )
                        if logger:
                            logger.debug(
                                f"    ✅ Bullish FVG #{len(fvg_zones)}: "
                                f"Structure ending at candle {i}, Gap={gap_size:.6f}"
                            )

            # Check for bearish FVG
            if find_bearish:
                # Check if C3 is a bearish candle
                if c3["close"] < c3["open"]:
                    # Bearish FVG: C1.high < C3.low (gap exists)
                    gap_size = float(c3["low"]) - float(c1["high"])

                    if gap_size >= min_gap_threshold:
                        fvg_zones.append(
                            {
                                "fvg_type": "bearish",
                                "fvg_candle_idx": i,
                                "gap_size": gap_size,
                                "c1_high": float(c1["high"]),
                                "c3_low": float(c3["low"]),
                                "poi_candle": c3,  # The FVG candle (C3) becomes the POI
                                "zone_type": "resistance",  # Bearish FVG creates resistance zones
                            }
                        )
                        if logger:
                            logger.debug(
                                f"    ✅ Bearish FVG #{len(fvg_zones)}: "
                                f"Structure ending at candle {i}, Gap={gap_size:.6f}"
                            )

        if fvg_zones:
            if logger:
                logger.debug(f"Found {len(fvg_zones)} valid FVG events")
            return fvg_zones
        else:
            if logger:
                logger.debug("No valid FVG events found")
            return None

    except Exception as e:
        if logger:
            logger.debug(f"Error finding FVG-based POI: {e}")
        return None

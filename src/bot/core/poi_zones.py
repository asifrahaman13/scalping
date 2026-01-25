"""
POI Zone Creation - Core Component

Provides Point of Interest (POI) zone creation from swing analysis
for Smart Money Concept trading.

POI zones are price ranges where smart money is likely to have placed orders.

Zone logic by market direction:
- Bullish/Bearish: Full candle range (low to high) for broader zones
- Ranged: Wick ranges only for tighter, more precise zones
  - Resistance: Upper wick [max(open, close), high] - seller rejection
  - Support: Lower wick [low, min(open, close)] - buyer rejection

Used by:
- Service B (Liquidation Zone Analysis)
- Validation Scripts
"""

import pandas as pd
from typing import List, Tuple, Dict, Any


def create_poi_zones_from_swings(
    df: pd.DataFrame,
    swing_highs: List[Tuple[int, float]],
    swing_lows: List[Tuple[int, float]],
    max_resistance_zones: int = 2,
    max_support_zones: int = 2,
    direction: str = "ranged",
) -> List[Dict[str, Any]]:
    """
    Create POI zones from swing candles for market structure.

    This function selects the most significant swing points:
    - Top N swing highs (highest prices) become resistance zones
    - Bottom N swing lows (lowest prices) become support zones

    Zone definitions vary by direction:
    - Bullish/Bearish: Full candle range (low to high)
    - Ranged: Wick ranges only
      - Resistance: Upper wick = [max(open, close), high]
      - Support: Lower wick = [low, min(open, close)]

    Args:
        df: DataFrame with OHLCV data
        swing_highs: List of (index, price) tuples for swing highs
        swing_lows: List of (index, price) tuples for swing lows
        max_resistance_zones: Maximum number of resistance zones to create (default: 2)
        max_support_zones: Maximum number of support zones to create (default: 2)
        direction: Market direction - "bullish", "bearish", or "ranged" (default: "ranged")

    Returns:
        List of POI zone dictionaries with zone boundaries and metadata
    """
    poi_zones: List[Dict[str, Any]] = []
    use_wick_zones = direction == "ranged"

    # Select top N swing highs (highest prices) for resistance zones
    if swing_highs:
        # Sort swing highs by price descending (highest first)
        sorted_highs = sorted(swing_highs, key=lambda x: x[1], reverse=True)
        top_highs = sorted_highs[:max_resistance_zones]

        for swing_idx, swing_high_price in top_highs:
            swing_candle = df.iloc[swing_idx]  # The candle where swing high was formed

            if use_wick_zones:
                # Ranged: Use upper wick range [max(open, close), high]
                candle_body_top = max(
                    float(swing_candle["open"]), float(swing_candle["close"])
                )
                zone_low = candle_body_top
                zone_high = float(swing_candle["high"])
            else:
                # Bullish/Bearish: Use full candle range [low, high]
                zone_low = float(swing_candle["low"])
                zone_high = float(swing_candle["high"])

            poi_zones.append(
                {
                    "swing_idx": swing_idx,
                    "swing_price": float(swing_high_price),
                    "poi_candle": swing_candle,
                    "zone_type": "resistance",
                    "zone_low": zone_low,
                    "zone_high": zone_high,
                }
            )

    # Select bottom N swing lows (lowest prices) for support zones
    if swing_lows:
        # Sort swing lows by price ascending (lowest first)
        sorted_lows = sorted(swing_lows, key=lambda x: x[1])
        bottom_lows = sorted_lows[:max_support_zones]

        for swing_idx, swing_low_price in bottom_lows:
            swing_candle = df.iloc[swing_idx]  # The candle where swing low was formed

            if use_wick_zones:
                # Ranged: Use lower wick range [low, min(open, close)]
                candle_body_bottom = min(
                    float(swing_candle["open"]), float(swing_candle["close"])
                )
                zone_low = float(swing_candle["low"])
                zone_high = candle_body_bottom
            else:
                # Bullish/Bearish: Use full candle range [low, high]
                zone_low = float(swing_candle["low"])
                zone_high = float(swing_candle["high"])

            poi_zones.append(
                {
                    "swing_idx": swing_idx,
                    "swing_price": float(swing_low_price),
                    "poi_candle": swing_candle,
                    "zone_type": "support",
                    "zone_low": zone_low,
                    "zone_high": zone_high,
                }
            )

    return poi_zones

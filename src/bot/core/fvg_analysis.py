"""
Fair Value Gap (FVG) Analysis - Core Component

Provides Fair Value Gap detection for identifying POI zones
in Smart Money Concept analysis.

FVG is a 3-candle structure where a gap exists between candle 1 and candle 3.
These gaps often act as areas where price tends to return (fill the gap).

FVG Types:
- BULLISH FVG: Upward displacement creates gap BELOW C3 (support zone)
  Condition: C3.low > C1.high (price jumped UP, gap exists below)
  
- BEARISH FVG: Downward displacement creates gap ABOVE C3 (resistance zone)
  Condition: C1.low > C3.high (price dropped DOWN, gap exists above)

Validation:
1. ATR-based gap size validation: gap_size >= α × ATR(n)
2. Gap must not have been tested/filled by subsequent candles
3. C2 (displacement candle) color should match gap direction

Used by:
- Service B (Liquidation Zone Analysis)
- Validation Scripts
"""

import pandas as pd
from typing import List, Dict, Any, Optional
import logging

from bot.core.technical_indicators import calculate_atr


def find_fair_value_gaps(
    df: pd.DataFrame,
    direction: str,
    atr_multiplier: float = 0.15,
    atr_period: int = 20,
    logger: Optional[logging.Logger] = None,
) -> Optional[List[Dict[str, Any]]]:
    """
    Find Fair Value Gap (FVG) events that create POI zones.

    Algorithm:
    1. BULLISH FVG (support): C3.low > C1.high (upward gap, price jumped UP)
       - C2 should be bullish (displacement candle)
       - Creates SUPPORT zone (price may bounce when retesting)
       
    2. BEARISH FVG (resistance): C1.low > C3.high (downward gap, price dropped DOWN)
       - C2 should be bearish (displacement candle)
       - Creates RESISTANCE zone (price may reject when retesting)

    Args:
        df: DataFrame with OHLCV data
        direction: "bullish", "bearish", or "ranged"
        atr_multiplier: Multiplier for ATR-based gap validation (α), default 0.15
        atr_period: Period for ATR calculation (n), default 20
        logger: Optional logger for debug output

    Returns:
        List of FVG-based POI zone dicts or None if none found
    """
    if len(df) < 3:  # Need at least 3 candles for FVG detection
        return None

    try:
        # Calculate ATR for gap validation
        atr = calculate_atr(df, period=atr_period)
        min_gap_threshold = atr * atr_multiplier

        if logger:
            logger.debug(
                f"FVG Detection: ATR({atr_period})={atr:.6f}, "
                f"min_gap_threshold={min_gap_threshold:.6f} (α={atr_multiplier})"
            )

        fvg_zones: List[Dict[str, Any]] = []

        if logger:
            logger.debug(f"Scanning {len(df)} candles for FVG events...")

        # Determine which FVG types to find based on market direction
        find_bullish = direction in ("bullish", "ranged")
        find_bearish = direction in ("bearish", "ranged")

        for i in range(2, len(df)):  # Start from third candle (need C1, C2, C3)
            c1 = df.iloc[i - 2]  # Reference candle
            c2 = df.iloc[i - 1]  # Displacement candle (the aggressive move)
            c3 = df.iloc[i]      # Confirmation candle

            # ═══════════════════════════════════════════════════════════════════
            # BULLISH FVG CHECK (Upward gap - creates SUPPORT)
            # Gap exists BELOW C3: C3.low > C1.high
            # ═══════════════════════════════════════════════════════════════════
            if find_bullish:
                # Check if C2 is a bullish displacement candle (strong up move)
                c2_is_bullish = c2["close"] > c2["open"]
                
                if c2_is_bullish:
                    # Bullish FVG: C3.low > C1.high (gap exists below C3)
                    # Price jumped UP, leaving a gap between C1's high and C3's low
                    gap_bottom = float(c1["high"])  # Lower boundary of gap
                    gap_top = float(c3["low"])      # Upper boundary of gap
                    gap_size = gap_top - gap_bottom

                    if gap_size >= min_gap_threshold:
                        # Check if gap has already been tested by subsequent candles
                        is_tested = _is_gap_tested_bullish(
                            df, i, gap_top, gap_bottom, logger
                        )

                        if not is_tested:
                            fvg_zones.append(
                                {
                                    "fvg_type": "bullish",
                                    "fvg_candle_idx": i,
                                    "gap_size": gap_size,
                                    "gap_top": gap_top,      # C3.low
                                    "gap_bottom": gap_bottom,  # C1.high
                                    "c1_high": gap_bottom,
                                    "c3_low": gap_top,
                                    "poi_candle": c3,
                                    "zone_type": "support",  # Bullish FVG = support
                                    "atr": atr,
                                    "atr_multiplier": atr_multiplier,
                                }
                            )
                            if logger:
                                logger.debug(
                                    f"    ✅ Bullish FVG #{len(fvg_zones)}: "
                                    f"candle {i}, gap={gap_size:.6f}, "
                                    f"range=[{gap_bottom:.6f}, {gap_top:.6f}], "
                                    f"threshold={min_gap_threshold:.6f}"
                                )
                        else:
                            if logger:
                                logger.debug(
                                    f"    ❌ Bullish FVG at candle {i} REJECTED: "
                                    f"gap already tested/filled"
                                )
                    else:
                        if logger and gap_size > 0:
                            logger.debug(
                                f"    ⚠️ Bullish FVG at candle {i} REJECTED: "
                                f"gap={gap_size:.6f} < threshold={min_gap_threshold:.6f}"
                            )

            # ═══════════════════════════════════════════════════════════════════
            # BEARISH FVG CHECK (Downward gap - creates RESISTANCE)
            # Gap exists ABOVE C3: C1.low > C3.high
            # ═══════════════════════════════════════════════════════════════════
            if find_bearish:
                # Check if C2 is a bearish displacement candle (strong down move)
                c2_is_bearish = c2["close"] < c2["open"]
                
                if c2_is_bearish:
                    # Bearish FVG: C1.low > C3.high (gap exists above C3)
                    # Price dropped DOWN, leaving a gap between C3's high and C1's low
                    gap_bottom = float(c3["high"])  # Lower boundary of gap
                    gap_top = float(c1["low"])      # Upper boundary of gap
                    gap_size = gap_top - gap_bottom

                    if gap_size >= min_gap_threshold:
                        # Check if gap has already been tested by subsequent candles
                        is_tested = _is_gap_tested_bearish(
                            df, i, gap_top, gap_bottom, logger
                        )

                        if not is_tested:
                            fvg_zones.append(
                                {
                                    "fvg_type": "bearish",
                                    "fvg_candle_idx": i,
                                    "gap_size": gap_size,
                                    "gap_top": gap_top,      # C1.low
                                    "gap_bottom": gap_bottom,  # C3.high
                                    "c1_low": gap_top,
                                    "c3_high": gap_bottom,
                                    "poi_candle": c3,
                                    "zone_type": "resistance",  # Bearish FVG = resistance
                                    "atr": atr,
                                    "atr_multiplier": atr_multiplier,
                                }
                            )
                            if logger:
                                logger.debug(
                                    f"    ✅ Bearish FVG #{len(fvg_zones)}: "
                                    f"candle {i}, gap={gap_size:.6f}, "
                                    f"range=[{gap_bottom:.6f}, {gap_top:.6f}], "
                                    f"threshold={min_gap_threshold:.6f}"
                                )
                        else:
                            if logger:
                                logger.debug(
                                    f"    ❌ Bearish FVG at candle {i} REJECTED: "
                                    f"gap already tested/filled"
                                )
                    else:
                        if logger and gap_size > 0:
                            logger.debug(
                                f"    ⚠️ Bearish FVG at candle {i} REJECTED: "
                                f"gap={gap_size:.6f} < threshold={min_gap_threshold:.6f}"
                            )

        if fvg_zones:
            if logger:
                logger.debug(f"Found {len(fvg_zones)} valid FVG events (untested)")
            return fvg_zones
        else:
            if logger:
                logger.debug("No valid FVG events found")
            return None

    except Exception as e:
        if logger:
            logger.debug(f"Error finding FVG-based POI: {e}")
        return None


def _is_gap_tested_bullish(
    df: pd.DataFrame,
    fvg_candle_idx: int,
    gap_top: float,
    gap_bottom: float,
    logger: Optional[logging.Logger] = None,
) -> bool:
    """
    Check if a bullish FVG gap has already been tested by subsequent candles.

    A bullish FVG gap is BELOW C3 (between C1.high and C3.low).
    It's considered TESTED if any subsequent candle's LOW has dropped INTO the gap zone.

    Args:
        df: DataFrame with OHLCV data
        fvg_candle_idx: Index of the FVG candle (C3)
        gap_top: Top of the gap (C3.low)
        gap_bottom: Bottom of the gap (C1.high)
        logger: Optional logger

    Returns:
        True if gap has been tested, False if gap is still untested
    """
    # Check all candles AFTER the FVG candle
    for j in range(fvg_candle_idx + 1, len(df)):
        candle = df.iloc[j]
        candle_low = float(candle["low"])

        # If any subsequent candle's low has entered the gap zone, it's tested
        # For bullish FVG (gap below C3): check if candle.low <= gap_top (C3.low)
        if candle_low <= gap_top:
            if logger:
                logger.debug(
                    f"      Gap tested at candle {j}: low={candle_low:.6f} "
                    f"entered gap zone [{gap_bottom:.6f}, {gap_top:.6f}]"
                )
            return True

    return False


def _is_gap_tested_bearish(
    df: pd.DataFrame,
    fvg_candle_idx: int,
    gap_top: float,
    gap_bottom: float,
    logger: Optional[logging.Logger] = None,
) -> bool:
    """
    Check if a bearish FVG gap has already been tested by subsequent candles.

    A bearish FVG gap is ABOVE C3 (between C3.high and C1.low).
    It's considered TESTED if any subsequent candle's HIGH has risen INTO the gap zone.

    Args:
        df: DataFrame with OHLCV data
        fvg_candle_idx: Index of the FVG candle (C3)
        gap_top: Top of the gap (C1.low)
        gap_bottom: Bottom of the gap (C3.high)
        logger: Optional logger

    Returns:
        True if gap has been tested, False if gap is still untested
    """
    # Check all candles AFTER the FVG candle
    for j in range(fvg_candle_idx + 1, len(df)):
        candle = df.iloc[j]
        candle_high = float(candle["high"])

        # If any subsequent candle's high has entered the gap zone, it's tested
        # For bearish FVG (gap above C3): check if candle.high >= gap_bottom (C3.high)
        if candle_high >= gap_bottom:
            if logger:
                logger.debug(
                    f"      Gap tested at candle {j}: high={candle_high:.6f} "
                    f"entered gap zone [{gap_bottom:.6f}, {gap_top:.6f}]"
                )
            return True

    return False

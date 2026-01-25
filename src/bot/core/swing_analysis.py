"""
Swing Analysis - Core Component

Provides swing point detection, filtering, and clustering analysis
for market structure identification in Smart Money Concept analysis.

Used by:
- Service A (Direction Analysis)
- Validation Scripts
"""

import pandas as pd
from typing import List, Tuple


def find_swing_points(
    df: pd.DataFrame, lookback: int = 3
) -> Tuple[List[Tuple[int, float]], List[Tuple[int, float]]]:
    """
    Find swing highs and swing lows in the dataframe for market structure analysis.

    A swing high is a candle with a high that is higher than all candles
    within the lookback period on both sides.

    A swing low is a candle with a low that is lower than all candles
    within the lookback period on both sides.

    Args:
        df: DataFrame with OHLCV data (must have 'high' and 'low' columns)
        lookback: Number of candles to check on each side (default: 3)

    Returns:
        Tuple of (swing_highs, swing_lows) where each is a list of (index, price) tuples
    """
    swing_highs: List[Tuple[int, float]] = []
    swing_lows: List[Tuple[int, float]] = []

    # Need at least lookback*2 + 1 candles for swing detection
    if len(df) < lookback * 2 + 1:
        return swing_highs, swing_lows

    for i in range(lookback, len(df) - lookback):
        # Check for swing high (higher than candles on both sides)
        is_swing_high = True
        for j in range(-lookback, lookback + 1):
            if j != 0 and df.iloc[i]["high"] < df.iloc[i + j]["high"]:
                is_swing_high = False
                break
        if is_swing_high:
            swing_highs.append((i, float(df.iloc[i]["high"])))

        # Check for swing low (lower than candles on both sides)
        is_swing_low = True
        for j in range(-lookback, lookback + 1):
            if j != 0 and df.iloc[i]["low"] > df.iloc[i + j]["low"]:
                is_swing_low = False
                break
        if is_swing_low:
            swing_lows.append((i, float(df.iloc[i]["low"])))

    return swing_highs, swing_lows


def detect_swing_clustering(
    swings: List[Tuple[int, float]], threshold_percent: float = 0.5
) -> bool:
    """
    Detect if swings are clustered too close together.

    If consecutive swings are within threshold_percent of each other,
    they are considered clustered (indicating choppy/ranging market).

    Args:
        swings: List of (index, price) tuples representing swing points
        threshold_percent: Percentage threshold for considering swings "too close" (default: 0.5%)

    Returns:
        True if swings are clustered, False otherwise
    """
    if len(swings) < 2:
        return False

    prices = [price for _, price in swings]

    # Check for any two consecutive swings that are too close
    for i in range(len(prices) - 1):
        price1, price2 = prices[i], prices[i + 1]
        avg_price = (price1 + price2) / 2
        diff_percent = abs(price2 - price1) / avg_price * 100
        if diff_percent < threshold_percent:
            return True

    return False


def apply_bullish_criteria(
    df: pd.DataFrame,
    swing_highs: List[Tuple[int, float]],
    swing_lows: List[Tuple[int, float]],
) -> Tuple[List[Tuple[int, float]], List[Tuple[int, float]]]:
    """
    Apply bullish market criteria for swing filtering.

    Bullish criteria:
    - Valid highs: No previous high is higher (higher highs pattern)
    - Valid lows: No subsequent candle broke below (unbroken support)

    Args:
        df: DataFrame with OHLCV data
        swing_highs: List of (index, price) tuples for swing highs
        swing_lows: List of (index, price) tuples for swing lows

    Returns:
        Tuple of (bullish_highs, bullish_lows) filtered swing points
    """
    bullish_highs: List[Tuple[int, float]] = []
    bullish_lows: List[Tuple[int, float]] = []

    # Filter swing highs: each high should have no previous highs higher than it
    for i, (idx, high_price) in enumerate(swing_highs, 1):
        is_valid = True
        current_price = float(high_price)
        # Check all previous swing highs
        for j in range(i):
            prev_price = float(swing_highs[j][1])
            if prev_price > current_price:
                is_valid = False
                break
        if is_valid:
            bullish_highs.append((idx, high_price))

    # Filter swing lows: lows that were never broken
    for idx, low_price in swing_lows:
        unbroken = True
        current_low = float(low_price)
        for check_idx in range(idx + 1, len(df)):
            check_low = float(df.iloc[check_idx]["low"])
            if check_low < current_low:
                unbroken = False
                break
        if unbroken:
            bullish_lows.append((idx, low_price))

    return bullish_highs, bullish_lows


def apply_bearish_criteria(
    df: pd.DataFrame,
    swing_highs: List[Tuple[int, float]],
    swing_lows: List[Tuple[int, float]],
) -> Tuple[List[Tuple[int, float]], List[Tuple[int, float]]]:
    """
    Apply bearish market criteria for swing filtering.

    Bearish criteria:
    - Valid highs: No subsequent candle broke above (unbroken resistance)
    - Valid lows: No previous low is lower (lower lows pattern)

    Args:
        df: DataFrame with OHLCV data
        swing_highs: List of (index, price) tuples for swing highs
        swing_lows: List of (index, price) tuples for swing lows

    Returns:
        Tuple of (bearish_highs, bearish_lows) filtered swing points
    """
    bearish_highs: List[Tuple[int, float]] = []
    bearish_lows: List[Tuple[int, float]] = []

    # Filter swing highs: highs that were never broken
    for idx, high_price in swing_highs:
        unbroken = True
        current_high = float(high_price)
        for check_idx in range(idx + 1, len(df)):
            check_high = float(df.iloc[check_idx]["high"])
            if check_high > current_high:
                unbroken = False
                break
        if unbroken:
            bearish_highs.append((idx, high_price))

    # Filter swing lows: each low should have no previous lows lower than it
    for i, (idx, low_price) in enumerate(swing_lows, 1):
        is_valid = True
        current_low = float(low_price)
        # Check all previous swing lows
        for j in range(i):
            prev_low = float(swing_lows[j][1])
            if prev_low < current_low:
                is_valid = False
                break
        if is_valid:
            bearish_lows.append((idx, low_price))

    return bearish_highs, bearish_lows


def filter_swings_by_structure(
    df: pd.DataFrame, direction: str = "bullish"
) -> Tuple[List[Tuple[int, float]], List[Tuple[int, float]]]:
    """
    Filter swings using direction-specific logic.

    Combines find_swing_points with apply_bullish_criteria or apply_bearish_criteria
    based on the specified direction.

    Args:
        df: DataFrame with OHLCV data
        direction: "bullish" or "bearish" (default: "bullish")

    Returns:
        Tuple of (filtered_highs, filtered_lows) based on direction criteria
    """
    swing_highs, swing_lows = find_swing_points(df)

    if direction == "bullish":
        return apply_bullish_criteria(df, swing_highs, swing_lows)
    elif direction == "bearish":
        return apply_bearish_criteria(df, swing_highs, swing_lows)
    else:
        # For ranged or unknown, return raw swings
        return swing_highs, swing_lows


def count_swing_patterns(
    swing_highs: List[Tuple[int, float]],
    swing_lows: List[Tuple[int, float]],
) -> dict:
    """
    Count Higher Highs (HH), Higher Lows (HL), Lower Lows (LL), Lower Highs (LH).

    Compares consecutive swing points to identify market structure patterns.

    Args:
        swing_highs: List of (index, price) tuples for swing highs
        swing_lows: List of (index, price) tuples for swing lows

    Returns:
        Dictionary with counts: {"HH": int, "LH": int, "HL": int, "LL": int}
    """
    hh_count = 0  # Higher Highs
    lh_count = 0  # Lower Highs
    hl_count = 0  # Higher Lows
    ll_count = 0  # Lower Lows

    # Count Higher Highs and Lower Highs
    for i in range(1, len(swing_highs)):
        prev_high = float(swing_highs[i - 1][1])
        curr_high = float(swing_highs[i][1])
        if curr_high > prev_high:
            hh_count += 1
        elif curr_high < prev_high:
            lh_count += 1

    # Count Higher Lows and Lower Lows
    for i in range(1, len(swing_lows)):
        prev_low = float(swing_lows[i - 1][1])
        curr_low = float(swing_lows[i][1])
        if curr_low > prev_low:
            hl_count += 1
        elif curr_low < prev_low:
            ll_count += 1

    return {"HH": hh_count, "LH": lh_count, "HL": hl_count, "LL": ll_count}


def analyze_market_structure(
    df: pd.DataFrame,
    min_pattern_count: int = 3,
    clustering_threshold: float = 0.5,
) -> dict:
    """
    Analyze market structure using HH/HL/LL/LH pattern counting.

    Algorithm:
    1. Detect swings
    2. Count HH / HL / LL / LH
    3. If HH >= min_count AND HL >= min_count → BULLISH
    4. Else if LL >= min_count AND LH >= min_count → BEARISH
    5. Else:
       - if highs_clustered AND lows_clustered → RANGED
       - else → UNDECIDED

    Args:
        df: DataFrame with OHLCV data
        min_pattern_count: Minimum count required for bullish/bearish (default: 3)
        clustering_threshold: Percentage threshold for clustering detection (default: 0.5%)

    Returns:
        Dictionary with:
        - direction: "bullish", "bearish", "ranged", or "undecided"
        - swing_highs: List of detected swing highs
        - swing_lows: List of detected swing lows
        - pattern_counts: {"HH": int, "LH": int, "HL": int, "LL": int}
        - highs_clustered: bool
        - lows_clustered: bool
    """
    # Step 1: Detect swings
    swing_highs, swing_lows = find_swing_points(df)

    # Step 2: Count HH / HL / LL / LH
    pattern_counts = count_swing_patterns(swing_highs, swing_lows)
    hh = pattern_counts["HH"]
    hl = pattern_counts["HL"]
    ll = pattern_counts["LL"]
    lh = pattern_counts["LH"]

    # Check clustering
    highs_clustered = detect_swing_clustering(swing_highs, clustering_threshold)
    lows_clustered = detect_swing_clustering(swing_lows, clustering_threshold)

    # Step 3-5: Determine direction
    if hh >= min_pattern_count and hl >= min_pattern_count:
        direction = "bullish"
    elif ll >= min_pattern_count and lh >= min_pattern_count:
        direction = "bearish"
    elif highs_clustered and lows_clustered:
        direction = "ranged"
    else:
        direction = "undecided"

    return {
        "direction": direction,
        "swing_highs": swing_highs,
        "swing_lows": swing_lows,
        "pattern_counts": pattern_counts,
        "highs_clustered": highs_clustered,
        "lows_clustered": lows_clustered,
    }

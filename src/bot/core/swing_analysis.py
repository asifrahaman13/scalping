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


def find_longest_increasing_subsequence(values: List[float]) -> List[int]:
    """
    Find the Longest Increasing Subsequence (LIS) in a list of values.
    
    Uses dynamic programming with binary search for O(n log n) complexity.
    
    Args:
        values: List of numeric values
        
    Returns:
        List of indices that form the longest increasing subsequence
    """
    if not values:
        return []
    
    n = len(values)
    # dp[i] = length of LIS ending at index i
    dp = [1] * n
    # parent[i] = previous index in the LIS ending at i
    parent = [-1] * n
    
    for i in range(1, n):
        for j in range(i):
            if values[j] < values[i] and dp[j] + 1 > dp[i]:
                dp[i] = dp[j] + 1
                parent[i] = j
    
    # Find the index with maximum LIS length
    max_length = max(dp)
    max_idx = dp.index(max_length)
    
    # Reconstruct the subsequence indices
    result = []
    idx = max_idx
    while idx != -1:
        result.append(idx)
        idx = parent[idx]
    
    return list(reversed(result))


def find_longest_decreasing_subsequence(values: List[float]) -> List[int]:
    """
    Find the Longest Decreasing Subsequence (LDS) in a list of values.
    
    Uses dynamic programming with O(n^2) complexity.
    
    Args:
        values: List of numeric values
        
    Returns:
        List of indices that form the longest decreasing subsequence
    """
    if not values:
        return []
    
    n = len(values)
    # dp[i] = length of LDS ending at index i
    dp = [1] * n
    # parent[i] = previous index in the LDS ending at i
    parent = [-1] * n
    
    for i in range(1, n):
        for j in range(i):
            if values[j] > values[i] and dp[j] + 1 > dp[i]:
                dp[i] = dp[j] + 1
                parent[i] = j
    
    # Find the index with maximum LDS length
    max_length = max(dp)
    max_idx = dp.index(max_length)
    
    # Reconstruct the subsequence indices
    result = []
    idx = max_idx
    while idx != -1:
        result.append(idx)
        idx = parent[idx]
    
    return list(reversed(result))


def analyze_market_structure(
    df: pd.DataFrame,
    lookback: int = 3,
    subsequence_threshold_pct: float = 50.0,
    min_swings_required: int = 3,
) -> dict:
    """
    Analyze market structure using Swing Subsequence algorithm.

    Algorithm:
    1. Detect raw swing highs and lows
    2. Find Longest Increasing Subsequence (LIS) and Longest Decreasing Subsequence (LDS)
       for both swing highs and swing lows
    3. Calculate the threshold based on percentage of total swings
    4. Determine direction:
       - BULLISH: LIS(highs) >= threshold AND LIS(lows) >= threshold (Higher Highs + Higher Lows)
       - BEARISH: LDS(highs) >= threshold AND LDS(lows) >= threshold (Lower Highs + Lower Lows)
       - RANGED: Otherwise

    Args:
        df: DataFrame with OHLCV data
        lookback: Number of candles to check on each side for swing detection (default: 3)
        subsequence_threshold_pct: Minimum % of swings required in subsequence (default: 50%)
        min_swings_required: Minimum number of swing points required for analysis (default: 3)

    Returns:
        Dictionary with:
        - direction: "bullish", "bearish", or "ranged"
        - swing_highs: List of detected swing highs
        - swing_lows: List of detected swing lows
        - lis_highs_length: Length of longest increasing subsequence in highs
        - lds_highs_length: Length of longest decreasing subsequence in highs
        - lis_lows_length: Length of longest increasing subsequence in lows
        - lds_lows_length: Length of longest decreasing subsequence in lows
        - lis_highs_indices: Indices forming the LIS in highs
        - lds_highs_indices: Indices forming the LDS in highs
        - lis_lows_indices: Indices forming the LIS in lows
        - lds_lows_indices: Indices forming the LDS in lows
        - highs_threshold: Required subsequence length for highs
        - lows_threshold: Required subsequence length for lows
    """
    # Step 1: Detect raw swings
    swing_highs, swing_lows = find_swing_points(df, lookback=lookback)

    # Default values if insufficient data
    if len(swing_highs) < min_swings_required or len(swing_lows) < min_swings_required:
        return {
            "direction": "ranged",
            "swing_highs": swing_highs,
            "swing_lows": swing_lows,
            "lis_highs_length": 0,
            "lds_highs_length": 0,
            "lis_lows_length": 0,
            "lds_lows_length": 0,
            "lis_highs_indices": [],
            "lds_highs_indices": [],
            "lis_lows_indices": [],
            "lds_lows_indices": [],
            "highs_threshold": 0,
            "lows_threshold": 0,
            "reason": f"Insufficient swings: {len(swing_highs)} highs, {len(swing_lows)} lows (need {min_swings_required})",
        }

    # Extract prices for subsequence analysis
    high_prices = [price for _, price in swing_highs]
    low_prices = [price for _, price in swing_lows]

    # Step 2: Find LIS and LDS for both highs and lows
    lis_highs_indices = find_longest_increasing_subsequence(high_prices)
    lds_highs_indices = find_longest_decreasing_subsequence(high_prices)
    lis_lows_indices = find_longest_increasing_subsequence(low_prices)
    lds_lows_indices = find_longest_decreasing_subsequence(low_prices)

    lis_highs_length = len(lis_highs_indices)
    lds_highs_length = len(lds_highs_indices)
    lis_lows_length = len(lis_lows_indices)
    lds_lows_length = len(lds_lows_indices)

    # Step 3: Calculate thresholds based on percentage
    highs_threshold = max(2, int(len(swing_highs) * subsequence_threshold_pct / 100))
    lows_threshold = max(2, int(len(swing_lows) * subsequence_threshold_pct / 100))

    # Step 4: Determine direction
    # BULLISH: Higher Highs (LIS in highs) + Higher Lows (LIS in lows)
    is_bullish = (
        lis_highs_length >= highs_threshold and lis_lows_length >= lows_threshold
    )
    
    # BEARISH: Lower Highs (LDS in highs) + Lower Lows (LDS in lows)
    is_bearish = (
        lds_highs_length >= highs_threshold and lds_lows_length >= lows_threshold
    )

    # Step 5: Calculate first-to-last delta for tiebreaker (used only in conflict)
    first_high_price = swing_highs[0][1]
    last_high_price = swing_highs[-1][1]
    first_low_price = swing_lows[0][1]
    last_low_price = swing_lows[-1][1]
    
    delta_highs = last_high_price - first_high_price
    delta_lows = last_low_price - first_low_price
    used_tiebreaker = False

    # Step 6: Determine direction with tiebreaker for conflicts
    if is_bullish and not is_bearish:
        direction = "bullish"
        reason = (
            f"LIS(highs)={lis_highs_length}>={highs_threshold} AND "
            f"LIS(lows)={lis_lows_length}>={lows_threshold}"
        )
    elif is_bearish and not is_bullish:
        direction = "bearish"
        reason = (
            f"LDS(highs)={lds_highs_length}>={highs_threshold} AND "
            f"LDS(lows)={lds_lows_length}>={lows_threshold}"
        )
    elif is_bullish and is_bearish:
        # CONFLICT: Both patterns valid → Use first-to-last delta as tiebreaker
        used_tiebreaker = True
        highs_increasing = delta_highs > 0
        lows_increasing = delta_lows > 0
        highs_decreasing = delta_highs < 0
        lows_decreasing = delta_lows < 0
        
        if highs_increasing and lows_increasing:
            direction = "bullish"
            reason = (
                f"TIEBREAKER: Both patterns valid, delta→BULLISH "
                f"(Δhighs={delta_highs:+.6f}↑, Δlows={delta_lows:+.6f}↑)"
            )
        elif highs_decreasing and lows_decreasing:
            direction = "bearish"
            reason = (
                f"TIEBREAKER: Both patterns valid, delta→BEARISH "
                f"(Δhighs={delta_highs:+.6f}↓, Δlows={delta_lows:+.6f}↓)"
            )
        else:
            direction = "ranged"
            reason = (
                f"TIEBREAKER: Both patterns valid, delta conflicting "
                f"(Δhighs={delta_highs:+.6f}, Δlows={delta_lows:+.6f})"
            )
    else:
        direction = "ranged"
        reason = (
            f"No clear trend: LIS(H)={lis_highs_length}, LDS(H)={lds_highs_length}, "
            f"LIS(L)={lis_lows_length}, LDS(L)={lds_lows_length} "
            f"(need {highs_threshold} for highs, {lows_threshold} for lows)"
        )

    return {
        "direction": direction,
        "swing_highs": swing_highs,
        "swing_lows": swing_lows,
        "lis_highs_length": lis_highs_length,
        "lds_highs_length": lds_highs_length,
        "lis_lows_length": lis_lows_length,
        "lds_lows_length": lds_lows_length,
        "lis_highs_indices": lis_highs_indices,
        "lds_highs_indices": lds_highs_indices,
        "lis_lows_indices": lis_lows_indices,
        "lds_lows_indices": lds_lows_indices,
        "highs_threshold": highs_threshold,
        "lows_threshold": lows_threshold,
        "delta_highs": delta_highs,
        "delta_lows": delta_lows,
        "used_tiebreaker": used_tiebreaker,
        "reason": reason,
    }

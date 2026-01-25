"""
Smart Money Concept - Core Analysis Components

This module contains the core analysis logic shared between:
- Service A (Direction Analysis)
- Service B (Liquidation Zone Analysis)
- Service C (Execution)
- Validation Scripts

All core trading logic is centralized here to ensure consistency
and eliminate code duplication across services and scripts.
"""

from bot.core.swing_analysis import (
    find_swing_points,
    filter_swings_by_structure,
    detect_swing_clustering,
    apply_bullish_criteria,
    apply_bearish_criteria,
    count_swing_patterns,
    analyze_market_structure,
)
from bot.core.fvg_analysis import find_fair_value_gaps
from bot.core.technical_indicators import calculate_atr
from bot.core.redis_keys import get_direction_key, get_liquidation_key
from bot.core.poi_zones import create_poi_zones_from_swings

__all__ = [
    # Swing Analysis
    "find_swing_points",
    "filter_swings_by_structure",
    "detect_swing_clustering",
    "apply_bullish_criteria",
    "apply_bearish_criteria",
    "count_swing_patterns",
    "analyze_market_structure",
    # FVG Analysis
    "find_fair_value_gaps",
    # Technical Indicators
    "calculate_atr",
    # Redis Keys
    "get_direction_key",
    "get_liquidation_key",
    # POI Zones
    "create_poi_zones_from_swings",
]

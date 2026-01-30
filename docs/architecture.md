# Service Architecture

This document describes the refactored architecture of the Smart Money Concept trading system services.

## Design Principles

The services follow these clean code principles:

1. **Single Responsibility Principle (SRP)**: Each method does one thing only
2. **Abstraction**: Abstract interfaces define contracts, implementations are separate
3. **Dataclasses**: Immutable data structures for configuration and results
4. **Code Reuse**: Validation scripts and backtest reuse service methods directly

---

## Service A: Direction Analysis

**File**: `src/bot/services/smart_money/service_a_direction.py`

### Class Hierarchy

```
┌─────────────────────────────────────────────────────────────────┐
│                         Data Classes                             │
├─────────────────────────────────────────────────────────────────┤
│  DirectionConfig    - All configuration parameters               │
│  SwingData          - Container for swing points                 │
│  DirectionResult    - Result of direction analysis               │
└─────────────────────────────────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────────┐
│            DirectionServiceInterface (Abstract)                  │
├─────────────────────────────────────────────────────────────────┤
│  + analyze_symbol()      - Analyze single symbol                 │
│  + run_analysis_cycle()  - Run one cycle for all symbols         │
│  + run_service()         - Run continuously                      │
└─────────────────────────────────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────────┐
│                 DirectionService (Implementation)                │
├─────────────────────────────────────────────────────────────────┤
│  INITIALIZATION (each does ONE thing):                           │
│  - _load_yaml_config()     - Load YAML file                      │
│  - _setup_logger()         - Create logger                       │
│  - _setup_redis()          - Create Redis client                 │
│  - _setup_api()            - Create API client                   │
│  - _parse_direction_config() - Parse config to dataclass         │
│  - _load_symbols()         - Load symbol list                    │
│  - _log_initialization()   - Log startup info                    │
│                                                                  │
│  DATA FETCHING:                                                  │
│  - _fetch_candles()        - Fetch OHLCV data                    │
│                                                                  │
│  SWING DETECTION:                                                │
│  - _detect_swing_points()  - Find swing highs/lows               │
│                                                                  │
│  DIRECTION ANALYSIS:                                             │
│  - _analyze_direction_from_swings() - Determine direction        │
│  - _filter_swings_by_direction()    - Filter by market type      │
│                                                                  │
│  CASCADE DETECTION:                                              │
│  - _run_cascade_detection()  - Try multiple configs              │
│  - _has_sufficient_data()    - Check data availability           │
│  - _has_sufficient_swings()  - Check swing availability          │
│                                                                  │
│  REDIS PUBLISHING:                                               │
│  - _publish_direction()      - Publish to Redis                  │
│  - _build_direction_data()   - Build data dict                   │
│  - _store_in_redis()         - Store in Redis                    │
│                                                                  │
│  BATCH PROCESSING:                                               │
│  - _analyze_all_symbols()    - Analyze all in batches            │
│  - _analyze_batch()          - Analyze single batch              │
└─────────────────────────────────────────────────────────────────┘
```

### DirectionConfig Dataclass

```python
@dataclass
class DirectionConfig:
    timeframe: str
    direction_ttl: int
    analysis_interval_seconds: int
    direction_cascade: List[List[int]]  # [[candles, lookback], ...]
    min_swings_required: int
    subsequence_threshold_pct: float
    tiebreaker_delta_threshold_pct: float
    manipulation_filter_enabled: bool
    manipulation_wick_threshold: float
    manipulation_atr_multiplier: float
```

---

## Service B: Liquidation Zone Identification

**File**: `src/bot/services/smart_money/service_b_liquidation.py`

### Class Hierarchy

```
┌─────────────────────────────────────────────────────────────────┐
│                         Data Classes                             │
├─────────────────────────────────────────────────────────────────┤
│  LiquidationConfig  - All configuration parameters               │
│  DirectionData      - Direction data from Service A              │
│  POIZone            - A Point of Interest zone                   │
│  LiquidationResult  - Result of liquidation analysis             │
└─────────────────────────────────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────────┐
│            LiquidationServiceInterface (Abstract)                │
├─────────────────────────────────────────────────────────────────┤
│  + analyze_symbol()      - Analyze single symbol                 │
│  + run_analysis_cycle()  - Run one cycle for all symbols         │
│  + run_service()         - Run continuously                      │
└─────────────────────────────────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────────┐
│               LiquidationService (Implementation)                │
├─────────────────────────────────────────────────────────────────┤
│  INITIALIZATION:                                                 │
│  - _load_yaml_config()           - Load YAML file                │
│  - _setup_logger()               - Create logger                 │
│  - _setup_redis()                - Create Redis client           │
│  - _setup_api()                  - Create API client             │
│  - _parse_liquidation_config()   - Parse config to dataclass     │
│  - _load_symbols()               - Load symbol list              │
│                                                                  │
│  DATA FETCHING:                                                  │
│  - _fetch_candles()              - Fetch OHLCV data              │
│  - _get_direction_data()         - Get from Service A via Redis  │
│                                                                  │
│  SWING DETECTION:                                                │
│  - _detect_swing_points()        - Find swing highs/lows         │
│                                                                  │
│  BOS DETECTION:                                                  │
│  - _find_bullish_bos_zones()     - Find bullish BOS events       │
│  - _find_bearish_bos_zones()     - Find bearish BOS events       │
│                                                                  │
│  FVG DETECTION:                                                  │
│  - _find_fvg_zones()             - Find Fair Value Gaps          │
│  - _filter_fvg_by_direction()    - Filter FVG by market type     │
│                                                                  │
│  RANGED ZONES:                                                   │
│  - _create_ranged_zones()        - Create swing-based zones      │
│                                                                  │
│  ZONE BUILDING:                                                  │
│  - _find_all_poi_zones()         - Orchestrate zone finding      │
│  - _build_liquidation_zone()     - Build POIZone from raw data   │
│  - _find_liquidation_zones()     - Find all zones for symbol     │
│                                                                  │
│  REDIS PUBLISHING:                                               │
│  - _publish_liquidation_data()   - Publish to Redis              │
└─────────────────────────────────────────────────────────────────┘
```

---

## Service C: Trade Execution

**File**: `src/bot/services/smart_money/service_c_execution.py`

### Class Hierarchy

```
┌─────────────────────────────────────────────────────────────────┐
│                         Data Classes                             │
├─────────────────────────────────────────────────────────────────┤
│  ExecutionConfig    - All config parameters (60+ settings)       │
│  PatternResult      - Result of pattern detection                │
│  TradeResult        - Result of trade execution                  │
└─────────────────────────────────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────────┐
│            ExecutionServiceInterface (Abstract)                  │
├─────────────────────────────────────────────────────────────────┤
│  + analyze_symbol()      - Analyze single symbol                 │
│  + run_analysis_cycle()  - Run one cycle                         │
│  + run_service()         - Run continuously                      │
└─────────────────────────────────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────────┐
│                ExecutionService (Implementation)                 │
├─────────────────────────────────────────────────────────────────┤
│  INITIALIZATION:                                                 │
│  - _load_yaml_config()         - Load YAML file                  │
│  - _setup_logger()             - Create logger with rotation     │
│  - _setup_redis()              - Create Redis client             │
│  - _setup_api()                - Create API client               │
│  - _parse_execution_config()   - Parse config to dataclass       │
│  - _load_symbols()             - Load symbol list                │
│                                                                  │
│  DATA FETCHING:                                                  │
│  - _fetch_candles()            - Fetch OHLCV data                │
│  - _get_liquidation_zones()    - Get zones from Redis            │
│  - _get_direction_data()       - Get direction from Redis        │
│  - _get_current_price()        - Get live price from API         │
│  - _get_active_symbols()       - Get symbols with zones          │
│                                                                  │
│  TP MULTIPLIER CALCULATION:                                      │
│  - _get_tp_multiplier()        - Fixed TP by direction           │
│  - _get_adaptive_tp_multiplier() - Adaptive TP from brackets     │
│  - _get_pattern_tp_multiplier()  - Per-pattern adaptive TP       │
│                                                                  │
│  ATR CALCULATION:                                                │
│  - _calculate_range_atr()      - ATR from candle ranges          │
│                                                                  │
│  SWING POINT DETECTION:                                          │
│  - _check_swing_point_pattern()   - Main swing check             │
│  - _check_bullish_swing_point()   - Bullish swing logic          │
│  - _check_bearish_swing_point()   - Bearish swing logic          │
│  - _candle_to_dict()              - Convert candle to dict       │
│  - _detect_reversal_pattern_in_zone() - Find patterns in zone    │
│                                                                  │
│  BREAKOUT CANDLE DETECTION:                                      │
│  - _detect_breakout_candle_in_zone() - Find breakout in zone     │
│  - _check_breakout_candle()          - Validate single candle    │
│                                                                  │
│  SL/TP CALCULATION:                                              │
│  - _calculate_sl_tp()          - Calculate SL/TP prices          │
│                                                                  │
│  TRADE EXECUTION:                                                │
│  - _execute_trade()            - Execute market order            │
│  - _check_no_existing_position() - Check for open positions      │
│  - _save_execution_data()      - Save to Redis + MongoDB         │
│  - _save_trade_to_mongodb()    - Persist to MongoDB              │
│                                                                  │
│  SYMBOL ANALYSIS:                                                │
│  - _analyze_symbol()           - Full symbol analysis            │
└─────────────────────────────────────────────────────────────────┘
```

---

## Backtest Architecture

**File**: `scripts/backtest_simple.py`

The backtest reuses service methods directly instead of duplicating logic:

```
┌──────────────────────────────────────────────────────────────┐
│                    SimpleBacktester                           │
├──────────────────────────────────────────────────────────────┤
│  INIT:                                                        │
│  - Initializes DirectionService (for config + methods)        │
│  - Initializes ExecutionService (for config + methods)        │
│                                                               │
│  Direction Analysis (_analyze_direction):                     │
│  - Uses DirectionService._dir_config parameters               │
│  - Calls core swing_analysis module                           │
│                                                               │
│  POI Zones (_create_poi_zones):                              │
│  - Calls poi_zones.create_poi_zones_from_swings              │
│                                                               │
│  Pattern Detection (_check_pattern):                         │
│  - Calls ExecutionService._detect_breakout_candle_in_zone    │
│  - Calls ExecutionService._detect_reversal_pattern_in_zone   │
│                                                               │
│  SL/TP Calculation (_calculate_sl_tp):                       │
│  - Calls ExecutionService._get_pattern_tp_multiplier         │
│  - Calls ExecutionService._get_tp_multiplier                 │
└──────────────────────────────────────────────────────────────┘
```

### Code Reuse Benefits

| Component | Before (Duplicated) | After (Reused) |
|-----------|---------------------|----------------|
| Config parsing | 100+ lines | 0 lines (uses service) |
| Pattern detection | 200+ lines | 5 lines (calls service) |
| TP multiplier brackets | 50+ lines | 1 line (calls service) |
| **Total backtest lines** | **1231** | **555** |

---

## Validation Script Architecture

Validation scripts also reuse service methods:

```
┌───────────────────────────────────────────────────────────────────┐
│                      ValidationPrinter                            │
│                 (Single Responsibility: Output)                   │
├───────────────────────────────────────────────────────────────────┤
│  - print_header()           - Print validation header             │
│  - print_candle_info()      - Print candle data                   │
│  - print_swing_info()       - Print swing points                  │
│  - print_comparison()       - Print validation comparison         │
│  - print_summary()          - Print final summary                 │
└───────────────────────────────────────────────────────────────────┘
                              │
┌─────────────────────────────┴─────────────────────────────────────┐
│                         Validator                                  │
│                   (Reuses Service Methods)                         │
├───────────────────────────────────────────────────────────────────┤
│  Properties:                                                       │
│  - config → _service._config                                       │
│                                                                    │
│  Methods (delegate to service):                                    │
│  - _service._fetch_candles()                                       │
│  - _service._detect_swing_points()                                 │
│  - _service._run_cascade_detection()                               │
│  - _service._publish_direction()                                   │
└───────────────────────────────────────────────────────────────────┘
```

---

## Core Modules

The services delegate to these core modules for shared functionality:

| Module | Purpose | Used By |
|--------|---------|---------|
| `bot/core/swing_analysis.py` | Swing point detection, market structure | A, B, Backtest |
| `bot/core/poi_zones.py` | POI zone creation from swings | B, Backtest |
| `bot/core/fvg_analysis.py` | Fair Value Gap detection | B |
| `bot/core/technical_indicators.py` | ATR and other indicators | A, B, C |
| `bot/core/redis_keys.py` | Redis key generation | A, B, C |

---

## Summary

### Refactoring Metrics

| Service | Before | After | Reduction |
|---------|--------|-------|-----------|
| Service A | 746 lines | 525 lines | 30% |
| Service B | 847 lines | 550 lines | 35% |
| Service C | 2035 lines | 1100 lines | 46% |
| Backtest | 1231 lines | 555 lines | 55% |
| **Total** | **4859 lines** | **2730 lines** | **44%** |

### Key Improvements

1. **Abstract Interfaces**: All services now have abstract base classes
2. **Dataclasses**: Configuration is immutable and type-safe
3. **Single Responsibility**: Each method does exactly one thing
4. **Code Reuse**: Validation and backtest reuse service methods
5. **Testability**: Methods can be unit tested independently

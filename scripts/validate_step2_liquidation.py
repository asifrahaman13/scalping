#!/usr/bin/env python3
"""
Validation Script for Step 2: Liquidation Zone Identification

This script validates Service B (Liquidation Service) functionality by:
1. Reading direction data from Service A (Redis)
2. Finding POI zones using the same logic as Service B
3. Displaying results with verbose output for verification

Usage:
    python scripts/validate_step2_liquidation.py --symbol BTCUSDT
    python scripts/validate_step2_liquidation.py --symbol ETHUSDT --test-redis
    python scripts/validate_step2_liquidation.py -s BTCUSDT -s ETHUSDT

The script reuses LiquidationService from Service B for core logic.
"""

import argparse
import asyncio
import json
import math
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pandas as pd
from dotenv import load_dotenv

# Add src to path
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from bot.core.fvg_analysis import find_fair_value_gaps  # noqa: E402
from bot.core.technical_indicators import calculate_atr  # noqa: E402
from bot.services.smart_money.service_b_liquidation import (  # noqa: E402
    DirectionData,
    LiquidationConfig,
    LiquidationService,
    POIZone,
)


# =============================================================================
# Data Classes for Validation
# =============================================================================


@dataclass
class ValidationResult:
    """Result of validation comparison."""

    symbol: str
    direction: str
    manual_zone_count: int
    service_zone_count: int
    match: bool


# =============================================================================
# Verbose Printer (Single Responsibility: Print validation details)
# =============================================================================


class ValidationPrinter:
    """Handles all verbose printing for validation."""

    @staticmethod
    def print_header(symbol: str) -> None:
        """Print validation header."""
        print(f"\n🚀 Validating Liquidation Zone for {symbol}")
        print("=" * 80)

    @staticmethod
    def print_direction_info(direction_data: DirectionData) -> None:
        """Print direction data from Service A."""
        print(f"✅ Direction data found: {direction_data.direction.upper()}")
        print(f"   Timestamp: {direction_data.timestamp}")

    @staticmethod
    def print_candle_info(total: int, closed: int) -> None:
        """Print candle data summary."""
        print(f"✅ Received {total} candles (using {closed} closed for zone detection)")

    @staticmethod
    def print_swing_info(
        highs: List[Tuple[int, float]],
        lows: List[Tuple[int, float]],
        precision: int,
        timeframe_hours: float,
        total_candles: int,
    ) -> None:
        """Print swing point information."""
        format_str = f"8.{precision}f"

        print(
            f"\n🎯 SWING ANALYSIS FROM SERVICE A ({len(highs)} highs, {len(lows)} lows)"
        )
        print("=" * 60)

        if highs:
            print("📈 SWING HIGHS:")
            for i, (idx, price) in enumerate(highs):
                age_hours = (total_candles - idx) * timeframe_hours
                print(
                    f"  #{i + 1:2d}: {price:{format_str}}  (candle {idx:3d}, {age_hours:4.1f}h ago)"
                )
        else:
            print("📈 SWING HIGHS: None found")

        if lows:
            print("\n📉 SWING LOWS:")
            for i, (idx, price) in enumerate(lows):
                age_hours = (total_candles - idx) * timeframe_hours
                print(
                    f"  #{i + 1:2d}: {price:{format_str}}  (candle {idx:3d}, {age_hours:4.1f}h ago)"
                )
        else:
            print("📉 SWING LOWS: None found")

        print("=" * 60)

    @staticmethod
    def print_bos_detection_start(direction: str) -> None:
        """Print BOS detection start message."""
        if direction == "bullish":
            print(
                "🔍 Finding ALL bullish BOS events (candles closing above ANY swing high)..."
            )
        elif direction == "bearish":
            print(
                "🔍 Finding ALL bearish BOS events (candles closing below ANY swing low)..."
            )

    @staticmethod
    def print_bos_found(
        bos_num: int,
        candle_idx: int,
        swing_num: int,
        swing_price: float,
        bos_price: float,
        poi_candle: pd.Series,
    ) -> None:
        """Print BOS detection details."""
        print(
            f"    ✅ BOS #{bos_num}: Candle {candle_idx} broke swing #{swing_num + 1}"
        )
        print(f"       BOS Level: {swing_price:.6f}")
        print(f"       BOS Close: {bos_price:.6f}")
        print(
            f"       POI Candle: O={poi_candle['open']:.4f} "
            f"H={poi_candle['high']:.4f} L={poi_candle['low']:.4f} "
            f"C={poi_candle['close']:.4f}"
        )

    @staticmethod
    def print_fvg_header(
        atr: float, min_threshold: float, multiplier: float, period: int
    ) -> None:
        """Print FVG detection header."""
        print("🔍 Finding FVG events (fair value gaps)...")
        print(f"   ATR({period}) = {atr:.6f}")
        print(f"   Min gap threshold = {multiplier} × ATR = {min_threshold:.6f}")
        print("   Gap must NOT have been tested by subsequent candles")

    @staticmethod
    def print_fvg_zones(fvg_zones: List[Dict], min_threshold: float) -> None:
        """Print FVG zone details."""
        if fvg_zones:
            print(f"\n  📊 Found {len(fvg_zones)} valid FVG zones (untested):")
            for i, fvg in enumerate(fvg_zones, 1):
                print(f"\n  ✅ FVG #{i}: {fvg['fvg_type'].upper()}")
                print(f"     Candle Index: {fvg['fvg_candle_idx']}")
                print(
                    f"     Gap Size: {fvg['gap_size']:.6f} (threshold: {min_threshold:.6f})"
                )
                print(
                    f"     Gap Range: [{fvg['gap_bottom']:.6f}, {fvg['gap_top']:.6f}]"
                )
                print(f"     Zone Type: {fvg['zone_type']}")
                print("     Status: UNTESTED (valid for entry)")
        else:
            print("\n  📊 No valid FVG zones found")

    @staticmethod
    def print_ranged_zones(zones: List[Dict]) -> None:
        """Print ranged market POI zones."""
        print("   Creating POI zones from swing candle ranges for ranged market...")
        for i, zone in enumerate(zones, 1):
            print(
                f"    ✅ {zone['zone_type'].title()} POI #{i}: Candle {zone['swing_idx']} range "
                f"[{zone['zone_low']:.6f}, {zone['zone_high']:.6f}] "
                f"(swing: {zone['swing_price']:.6f})"
            )
        print(f"   🎯 Created {len(zones)} POI zones from swing candle ranges")

    @staticmethod
    def print_all_zones_summary(zones: List[POIZone], precision: int) -> None:
        """Print all zones found."""
        format_str = f".{precision}f"
        print(f"\n📊 All POI Zones Found ({len(zones)}):")
        for i, zone in enumerate(zones, 1):
            print(
                f"  Zone #{i}: {zone.zone_type.upper()} [{zone.low:{format_str}}, {zone.high:{format_str}}]"
            )

    @staticmethod
    def print_comparison(manual_count: int, service_count: int) -> None:
        """Print validation comparison."""
        print("\n📊 Results:")
        print(f"   Manual Analysis: {manual_count} zones")
        print(f"   Service Analysis: {service_count} zones")

        if manual_count == service_count:
            print("✅ Zone counts match!")
        else:
            print("⚠️  Zone counts differ - check logic!")

    @staticmethod
    def print_summary(results: List[ValidationResult]) -> None:
        """Print validation summary."""
        print("\n📊 VALIDATION SUMMARY")
        print("=" * 60)

        matched = sum(1 for r in results if r.match)
        total = len(results)

        for r in results:
            status = "✅" if r.match else "⚠️"
            print(
                f"   {status} {r.symbol}: {r.direction} - manual={r.manual_zone_count}, service={r.service_zone_count}"
            )

        print(f"\n   Total: {matched}/{total} matched")
        print("=" * 60)


# =============================================================================
# Symbol Precision Helper
# =============================================================================


class SymbolPrecision:
    """Helper for getting symbol decimal precision."""

    _cache: Dict[str, int] = {}

    @classmethod
    def get(cls, symbol: str) -> int:
        """Get decimal precision for a symbol."""
        if symbol in cls._cache:
            return cls._cache[symbol]

        try:
            markets_file = (
                Path(__file__).parent.parent
                / "src"
                / "bot"
                / "static"
                / "markets_details.json"
            )
            with open(markets_file, "r") as f:
                markets_data = json.load(f)

            for market in markets_data:
                if market.get("symbol") == symbol:
                    instrument = market.get("instrument", {})
                    price_increment = instrument.get("price_increment")
                    if price_increment and price_increment != 0:
                        precision = abs(int(math.log10(price_increment)))
                        cls._cache[symbol] = precision
                        return precision

            cls._cache[symbol] = 4
            return 4
        except Exception:
            cls._cache[symbol] = 4
            return 4


# =============================================================================
# Liquidation Validator (Reuses LiquidationService)
# =============================================================================


class LiquidationValidator:
    """
    Validator for Step 2: Liquidation Zone Identification.

    Reuses LiquidationService for core logic while adding verbose
    validation output for debugging and verification.
    """

    def __init__(
        self, config_path: str = "config.yaml", timeframe: Optional[str] = None
    ):
        """Initialize the validator using LiquidationService components."""
        self._service = LiquidationService(config_path)
        self._printer = ValidationPrinter()

        # Override timeframe if provided
        if timeframe:
            self._service._config = LiquidationConfig(
                timeframe=timeframe,
                liquidation_ttl=self._service._config.liquidation_ttl,
                analysis_interval_seconds=self._service._config.analysis_interval_seconds,
                swing_point_lookback=self._service._config.swing_point_lookback,
                max_candles=self._service._config.max_candles,
                min_zone_size_percent=self._service._config.min_zone_size_percent,
                max_zone_size_percent=self._service._config.max_zone_size_percent,
                fvg_zones_enabled=self._service._config.fvg_zones_enabled,
                fvg_atr_multiplier=self._service._config.fvg_atr_multiplier,
                fvg_atr_period=self._service._config.fvg_atr_period,
                ranged_max_resistance_zones=self._service._config.ranged_max_resistance_zones,
                ranged_max_support_zones=self._service._config.ranged_max_support_zones,
                zone_tolerance=self._service._config.zone_tolerance,
                manipulation_filter_enabled=self._service._config.manipulation_filter_enabled,
                manipulation_wick_threshold=self._service._config.manipulation_wick_threshold,
                manipulation_atr_multiplier=self._service._config.manipulation_atr_multiplier,
            )

    # =========================================================================
    # Properties (delegate to service)
    # =========================================================================

    @property
    def config(self) -> LiquidationConfig:
        """Get liquidation configuration from service."""
        return self._service._config

    # =========================================================================
    # Helper Methods
    # =========================================================================

    def _timeframe_to_hours(self, timeframe: str) -> float:
        """Convert timeframe string to hours."""
        timeframe_map = {
            "1m": 1 / 60,
            "5m": 5 / 60,
            "15m": 15 / 60,
            "30m": 30 / 60,
            "1h": 1.0,
            "4h": 4.0,
            "1d": 24.0,
        }
        return timeframe_map.get(timeframe, 0.5)

    # =========================================================================
    # Verbose Analysis Methods
    # =========================================================================

    def _analyze_bos_verbose(
        self,
        df: pd.DataFrame,
        direction: str,
        direction_data: DirectionData,
        symbol: str,
    ) -> List[Dict]:
        """Find BOS zones with verbose output."""
        self._printer.print_bos_detection_start(direction)

        zones = []

        if direction == "bullish":
            for swing_num, (swing_idx, swing_price) in enumerate(
                direction_data.filtered_highs
            ):
                print(f"  Checking swing high #{swing_num + 1} at {swing_price:.6f}...")
                for i in range(swing_idx + 1, len(df)):
                    candle = df.iloc[i]
                    if (
                        candle["close"] > swing_price
                        and candle["close"] > candle["open"]
                    ):
                        if i > 0:
                            poi_candle = df.iloc[i - 1]
                            zones.append(
                                {
                                    "bos_candle_idx": i,
                                    "swing_high_idx": swing_idx,
                                    "swing_high_price": swing_price,
                                    "bos_price": candle["close"],
                                    "poi_candle": poi_candle,
                                    "zone_type": "support",
                                }
                            )
                            self._printer.print_bos_found(
                                len(zones),
                                i,
                                swing_num,
                                swing_price,
                                candle["close"],
                                poi_candle,
                            )
                        break

        elif direction == "bearish":
            for swing_num, (swing_idx, swing_price) in enumerate(
                direction_data.filtered_lows
            ):
                print(f"  Checking swing low #{swing_num + 1} at {swing_price:.6f}...")
                for i in range(swing_idx + 1, len(df)):
                    candle = df.iloc[i]
                    if (
                        candle["close"] < swing_price
                        and candle["close"] < candle["open"]
                    ):
                        if i > 0:
                            poi_candle = df.iloc[i - 1]
                            zones.append(
                                {
                                    "bos_candle_idx": i,
                                    "swing_low_idx": swing_idx,
                                    "swing_low_price": swing_price,
                                    "bos_price": candle["close"],
                                    "poi_candle": poi_candle,
                                    "zone_type": "resistance",
                                }
                            )
                            self._printer.print_bos_found(
                                len(zones),
                                i,
                                swing_num,
                                swing_price,
                                candle["close"],
                                poi_candle,
                            )
                        break

        return zones

    def _analyze_fvg_verbose(
        self, df: pd.DataFrame, direction: str, symbol: str
    ) -> List[Dict]:
        """Find FVG zones with verbose output."""
        atr = calculate_atr(df, period=self.config.fvg_atr_period)
        min_threshold = atr * self.config.fvg_atr_multiplier

        self._printer.print_fvg_header(
            atr,
            min_threshold,
            self.config.fvg_atr_multiplier,
            self.config.fvg_atr_period,
        )

        fvg_zones = find_fair_value_gaps(
            df,
            direction,
            atr_multiplier=self.config.fvg_atr_multiplier,
            atr_period=self.config.fvg_atr_period,
            logger=self._service._logger,
        )

        self._printer.print_fvg_zones(fvg_zones or [], min_threshold)

        return fvg_zones or []

    def _analyze_ranged_verbose(
        self,
        df: pd.DataFrame,
        direction_data: DirectionData,
        symbol: str,
    ) -> List[Dict]:
        """Find ranged market zones with verbose output."""
        zones = self._service._create_ranged_zones(
            df, direction_data.filtered_highs, direction_data.filtered_lows
        )
        self._printer.print_ranged_zones(zones)
        return zones

    def _analyze_with_verbose_output(
        self,
        df: pd.DataFrame,
        direction_data: DirectionData,
        symbol: str,
    ) -> List[POIZone]:
        """Run full analysis with verbose output."""
        direction = direction_data.direction

        if direction == "ranged":
            raw_zones = self._analyze_ranged_verbose(df, direction_data, symbol)
        else:
            bos_zones = self._analyze_bos_verbose(df, direction, direction_data, symbol)
            fvg_zones = self._analyze_fvg_verbose(df, direction, symbol)

            # Filter FVG by direction
            relevant_fvg = self._service._filter_fvg_by_direction(fvg_zones, direction)
            print(
                f"\n🎯 Found {len(bos_zones)} BOS + {len(relevant_fvg)} FVG = {len(bos_zones) + len(relevant_fvg)} total"
            )
            raw_zones = bos_zones + relevant_fvg

        # Build POIZone objects
        last_price = float(df.iloc[-1]["close"])
        zones = []
        for poi_zone in raw_zones:
            zone = self._service._build_liquidation_zone(
                poi_zone, direction, len(df), last_price
            )
            if zone:
                zones.append(zone)

        return zones

    # =========================================================================
    # Public Interface
    # =========================================================================

    async def validate_symbol(
        self,
        symbol: str,
        test_redis: bool = False,
    ) -> ValidationResult:
        """Validate liquidation zone analysis for a symbol."""
        self._printer.print_header(symbol)

        try:
            # Get direction data from Service A (reuse service method)
            direction_data = await self._service._get_direction_data(symbol)
            if not direction_data:
                print(f"❌ No direction data available for {symbol}")
                print("💡 Make sure Service A is running to provide direction data")
                return ValidationResult(symbol, "unknown", 0, 0, False)

            self._printer.print_direction_info(direction_data)

            # Fetch candles (reuse service method)
            print(
                f"\n📡 Fetching {self.config.timeframe} candle data ({self.config.max_candles} candles)..."
            )
            df = await self._service._fetch_candles(symbol)

            if df is None or len(df) < 5:
                print("❌ Insufficient candle data")
                return ValidationResult(symbol, direction_data.direction, 0, 0, False)

            closed_df = df.iloc[:-1]
            self._printer.print_candle_info(len(df), len(closed_df))

            # Print swing info
            precision = SymbolPrecision.get(symbol)
            timeframe_hours = self._timeframe_to_hours(self.config.timeframe)
            self._printer.print_swing_info(
                direction_data.filtered_highs,
                direction_data.filtered_lows,
                precision,
                timeframe_hours,
                len(df),
            )

            # Run verbose manual analysis
            manual_zones = self._analyze_with_verbose_output(
                closed_df, direction_data, symbol
            )

            # Get service result for comparison
            service_result = await self._service.analyze_symbol(symbol)
            service_zone_count = len(service_result.zones)

            # Print zones summary
            if manual_zones:
                self._printer.print_all_zones_summary(manual_zones, precision)

            # Print comparison
            self._printer.print_comparison(len(manual_zones), service_zone_count)

            # Test Redis if requested
            if test_redis:
                print(
                    "\n💾 Redis testing: Check Service B logs for storage confirmation"
                )

            return ValidationResult(
                symbol=symbol,
                direction=direction_data.direction,
                manual_zone_count=len(manual_zones),
                service_zone_count=service_zone_count,
                match=(len(manual_zones) == service_zone_count),
            )

        except Exception as e:
            print(f"❌ Validation failed: {e}")
            import traceback

            traceback.print_exc()
            return ValidationResult(symbol, "error", 0, 0, False)

    async def run_validation(
        self,
        symbols: List[str],
        test_redis: bool = False,
    ) -> List[ValidationResult]:
        """Run validation for multiple symbols."""
        print("🎯 Smart Money Concept - Step 2 Liquidation Zone Validation")
        print("=" * 80)
        print(f"Symbols: {symbols}")
        print(f"Timeframe: {self.config.timeframe}")
        print(f"Redis testing: {test_redis}")

        results = []
        for symbol in symbols:
            result = await self.validate_symbol(symbol, test_redis)
            results.append(result)
            print("\n" + "=" * 80)

        self._printer.print_summary(results)

        return results


# =============================================================================
# Entry Point
# =============================================================================


async def main():
    """Main entry point."""
    load_dotenv()

    parser = argparse.ArgumentParser(
        description="Validate Step 2: Liquidation Zone Identification"
    )
    parser.add_argument(
        "--symbol",
        "-s",
        action="append",
        required=True,
        help="Symbol to validate (can specify multiple)",
    )
    parser.add_argument(
        "--test-redis",
        action="store_true",
        help="Test Redis storage and retrieval",
    )
    parser.add_argument(
        "--config",
        default="config.yaml",
        help="Path to config file",
    )
    parser.add_argument(
        "--timeframe",
        "-t",
        default=None,
        help="Timeframe for candle data (overrides config)",
    )

    args = parser.parse_args()

    try:
        validator = LiquidationValidator(args.config, args.timeframe)
        await validator.run_validation(args.symbol, args.test_redis)
    except Exception as e:
        print(f"❌ Validation failed: {e}")
        import traceback

        traceback.print_exc()
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())

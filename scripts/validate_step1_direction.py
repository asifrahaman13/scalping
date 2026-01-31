#!/usr/bin/env python3
"""
Validation Script for Step 1: Direction Determination

This script validates Service A (Direction Service) functionality by:
1. Fetching real candle data from CoinDCX API
2. Running market structure analysis with verbose output
3. Displaying results for manual verification
4. Testing Redis storage/retrieval (optional)

Usage:
    python scripts/validate_step1_direction.py --symbol BTCUSDT --test-redis
    python scripts/validate_step1_direction.py --symbol ETHUSDT --timeframe 4h
    python scripts/validate_step1_direction.py -s BTCUSDT -s ETHUSDT

The script reuses DirectionService from Service A for core logic.
"""

import argparse
import asyncio
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Tuple

import pandas as pd
from dotenv import load_dotenv

# Add src to path
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from bot.core.swing_analysis import analyze_market_structure  # noqa: E402
from bot.services.smart_money.service_a_direction import (  # noqa: E402
    CascadeResult,
    DirectionConfig,
    DirectionService,
    SwingData,
)


# =============================================================================
# Data Classes for Validation Output
# =============================================================================


@dataclass
class ValidationResult:
    """Result of validation comparison."""

    symbol: str
    manual_direction: str
    service_direction: str
    match: bool
    cascade_level: int
    config_used: List[int]


# =============================================================================
# Verbose Printer (Single Responsibility: Print validation details)
# =============================================================================


class ValidationPrinter:
    """Handles all verbose printing for validation."""

    @staticmethod
    def print_header(symbol: str) -> None:
        """Print validation header."""
        print(f"\n🚀 Validating Direction Analysis for {symbol}")
        print("=" * 80)

    @staticmethod
    def print_candle_info(df: pd.DataFrame) -> None:
        """Print recent candle information."""
        print("📊 Recent candles (last 5):")
        for _, row in df.tail(5).iterrows():
            print(f"  Close: {row['close']:.8f}, Volume: {row['volume']:.2f}")

    @staticmethod
    def print_cascade_header(cascade_configs: List[List[int]]) -> None:
        """Print cascade detection header."""
        print("\n🔄 CASCADING DIRECTION DETECTION")
        print(f"   Cascade configs: {cascade_configs}")
        print("=" * 60)

    @staticmethod
    def print_cascade_level(
        idx: int, candles: int, lookback: int, swings: SwingData
    ) -> None:
        """Print cascade level info."""
        print(f"\n{'=' * 60}")
        print(f"🔍 CASCADE #{idx + 1}: {candles} candles, lookback {lookback}")
        print("=" * 60)
        print(f"📊 Raw swings: {len(swings.highs)} highs, {len(swings.lows)} lows")

    @staticmethod
    def print_raw_swings(swings: SwingData) -> None:
        """Print raw swing points."""
        if swings.highs:
            print("\n📈 RAW SWING HIGHS:")
            for i, (idx, price) in enumerate(swings.highs, 1):
                print(f"  High #{i}: {price:.8f} at candle index {idx}")

        if swings.lows:
            print("\n📉 RAW SWING LOWS:")
            for i, (idx, price) in enumerate(swings.lows, 1):
                print(f"  Low #{i}: {price:.8f} at candle index {idx}")

    @staticmethod
    def print_subsequence_analysis(result: dict, threshold_pct: float) -> None:
        """Print swing subsequence analysis details."""
        print("\n🔍 SWING SUBSEQUENCE ANALYSIS:")
        print(
            f"   LIS(highs) - Higher Highs: {result.get('lis_highs_length', 0)} "
            f"(threshold: {result.get('highs_threshold', 0)})"
        )
        print(
            f"   LDS(highs) - Lower Highs: {result.get('lds_highs_length', 0)} "
            f"(threshold: {result.get('highs_threshold', 0)})"
        )
        print(
            f"   LIS(lows) - Higher Lows: {result.get('lis_lows_length', 0)} "
            f"(threshold: {result.get('lows_threshold', 0)})"
        )
        print(
            f"   LDS(lows) - Lower Lows: {result.get('lds_lows_length', 0)} "
            f"(threshold: {result.get('lows_threshold', 0)})"
        )
        print(f"   Subsequence threshold: {threshold_pct}%")

    @staticmethod
    def print_subsequence_indices(
        result: dict,
        raw_highs: List[Tuple[int, float]],
        raw_lows: List[Tuple[int, float]],
    ) -> None:
        """Print subsequence indices and prices."""
        for key, label, raw_data in [
            ("lis_highs_indices", "LIS(highs)", raw_highs),
            ("lds_highs_indices", "LDS(highs)", raw_highs),
            ("lis_lows_indices", "LIS(lows)", raw_lows),
            ("lds_lows_indices", "LDS(lows)", raw_lows),
        ]:
            indices = result.get(key, [])
            if indices:
                prices = [raw_data[i][1] for i in indices if i < len(raw_data)]
                print(
                    f"   {label} indices: {indices} → prices: {[f'{p:.6f}' for p in prices]}"
                )

    @staticmethod
    def print_tiebreaker_info(result: dict, delta_threshold_pct: float) -> None:
        """Print tiebreaker information if used."""
        if not result.get("used_tiebreaker", False):
            return

        delta_highs = result.get("delta_highs", 0.0)
        delta_lows = result.get("delta_lows", 0.0)
        inconclusive = result.get("tiebreaker_inconclusive", False)

        if inconclusive:
            print(
                f"\n   🔄 TIEBREAKER INCONCLUSIVE (deltas < {delta_threshold_pct}% threshold):"
            )
        else:
            print("\n   🔄 TIEBREAKER USED (both LIS and LDS valid):")

        def arrow(x: float) -> str:
            return "↑" if x > 0 else "↓" if x < 0 else "→"

        print(f"      delta_highs = {delta_highs:+.2f}% ({arrow(delta_highs)})")
        print(f"      delta_lows = {delta_lows:+.2f}% ({arrow(delta_lows)})")

    @staticmethod
    def print_cascade_result(idx: int, direction: str, inconclusive: bool) -> None:
        """Print cascade level result."""
        suffix = " (tiebreaker inconclusive)" if inconclusive else ""
        print(f"\n   CASCADE #{idx + 1} RESULT: {direction.upper()}{suffix}")

    @staticmethod
    def print_final_classification(
        direction: str,
        reason: str,
        config_used: Optional[List[int]],
        filtered_highs: List[Tuple[int, float]],
        filtered_lows: List[Tuple[int, float]],
    ) -> None:
        """Print final market classification."""
        print("\n" + "=" * 60)
        print(f"📊 FINAL MARKET CLASSIFICATION (config: {config_used}):")

        emoji = {"bullish": "✅", "bearish": "✅", "ranged": "⚠️"}.get(direction, "❓")
        print(f"   {emoji} {direction.upper()} ({reason})")

        if direction == "bullish":
            print("\n📊 Filtered swings (bullish criteria):")
            print(f"   Higher Highs: {len(filtered_highs)}")
            print(f"   Higher Lows (unbroken): {len(filtered_lows)}")
        elif direction == "bearish":
            print("\n📊 Filtered swings (bearish criteria):")
            print(f"   Lower Highs (unbroken): {len(filtered_highs)}")
            print(f"   Lower Lows: {len(filtered_lows)}")
        else:
            print(
                f"\n📊 Using raw swings (ranged): {len(filtered_highs)} highs, {len(filtered_lows)} lows"
            )

    @staticmethod
    def print_filtered_swings(
        direction: str,
        filtered_highs: List[Tuple[int, float]],
        filtered_lows: List[Tuple[int, float]],
        df_len: int,
    ) -> None:
        """Print filtered swing points with descriptions."""
        criteria_high = {
            "bullish": "no previous higher (higher highs)",
            "bearish": "no subsequent higher (unbroken resistance)",
            "ranged": "valid swing points (ranged market)",
        }.get(direction, "selected criteria")

        criteria_low = {
            "bullish": "no subsequent lower (unbroken support)",
            "bearish": "no previous lower (lower lows)",
            "ranged": "valid swing points (ranged market)",
        }.get(direction, "selected criteria")

        if filtered_highs:
            print(f"\n✅ VALID SWING HIGHS ({criteria_high}):")
            for i, (idx, price) in enumerate(filtered_highs, 1):
                hours_ago = (df_len - idx) * 0.5
                print(f"  #{i}:   {price:.8f}  (candle {idx}, {hours_ago:.1f}h ago)")

        if filtered_lows:
            print(f"\n✅ VALID SWING LOWS ({criteria_low}):")
            for i, (idx, price) in enumerate(filtered_lows, 1):
                hours_ago = (df_len - idx) * 0.5
                print(f"  #{i}:   {price:.8f}  (candle {idx}, {hours_ago:.1f}h ago)")

    @staticmethod
    def print_comparison(manual: str, service: str) -> None:
        """Print comparison between manual and service analysis."""
        print("\n📊 Comparison:")
        print(f"   Manual Analysis: {manual.upper()}")
        print(f"   Service Analysis: {service.upper()}")

        if manual == service:
            print("✅ Results match!")
        else:
            print("⚠️  Results differ - check logic!")

    @staticmethod
    def print_redis_result(
        success: bool, key: str, direction: str, timestamp: str, ttl: int
    ) -> None:
        """Print Redis test result."""
        if success:
            print("✅ Redis data stored successfully")
            print(f"   Key: {key}")
            print(f"   Direction: {direction}")
            print(f"   Timestamp: {timestamp}")
            print(f"   TTL: {ttl} seconds remaining")
        else:
            print("❌ Failed to retrieve data from Redis")


# =============================================================================
# Direction Validator (Reuses DirectionService)
# =============================================================================


class DirectionValidator:
    """
    Validator for Step 1: Direction Determination.

    Reuses DirectionService for core logic while adding verbose
    validation output for debugging and verification.
    """

    def __init__(self, config_path: str = "config.yaml"):
        """Initialize the validator using DirectionService components."""
        # Reuse DirectionService for all core functionality
        self._service = DirectionService(config_path)
        self._printer = ValidationPrinter()

    # =========================================================================
    # Properties (delegate to service)
    # =========================================================================

    @property
    def config(self) -> DirectionConfig:
        """Get direction configuration from service."""
        return self._service._config

    @property
    def cascade_configs(self) -> List[List[int]]:
        """Get cascade configurations."""
        return self.config.direction_cascade

    # =========================================================================
    # Verbose Analysis (adds printing on top of service logic)
    # =========================================================================

    def _analyze_with_verbose_output(
        self, df: pd.DataFrame, symbol: str
    ) -> Tuple[
        str, List[Tuple[int, float]], List[Tuple[int, float]], Optional[List[int]]
    ]:
        """
        Run analysis with verbose output for validation.

        Uses the same logic as DirectionService but with detailed printing.

        Returns:
            Tuple of (direction, filtered_highs, filtered_lows, config_used)
        """
        self._printer.print_candle_info(df)
        self._printer.print_cascade_header(self.cascade_configs)

        final_direction = "ranged"
        final_filtered_highs: List[Tuple[int, float]] = []
        final_filtered_lows: List[Tuple[int, float]] = []
        final_raw_highs: List[Tuple[int, float]] = []
        final_raw_lows: List[Tuple[int, float]] = []
        final_reason = "no config succeeded"
        config_used: Optional[List[int]] = None

        for idx, cascade_config in enumerate(self.cascade_configs):
            candles_required, lookback = cascade_config

            # Check data availability (reuse service logic)
            if not self._service._has_sufficient_data(
                df, candles_required, symbol, idx
            ):
                print(
                    f"   ⚠️ Skipping - insufficient data ({len(df)} < {candles_required})"
                )
                continue

            # Get cascade subset
            cascade_df = df.tail(candles_required).copy()

            # Detect swing points (reuse service logic)
            swings = self._service._detect_swing_points(cascade_df, lookback)
            self._printer.print_cascade_level(idx, candles_required, lookback, swings)

            # Check swing availability (reuse service logic)
            if not self._service._has_sufficient_swings(swings, symbol, idx):
                print("   ⚠️ Insufficient swing points, trying next config...")
                continue

            # Print raw swings
            self._printer.print_raw_swings(swings)

            # Analyze direction using core module (same as service)
            result = analyze_market_structure(
                cascade_df,
                lookback=lookback,
                subsequence_threshold_pct=self.config.subsequence_threshold_pct,
                min_swings_required=self.config.min_swings_required,
                tiebreaker_delta_threshold_pct=self.config.tiebreaker_delta_threshold_pct,
                filter_manipulation=self.config.manipulation_filter_enabled,
                manipulation_wick_threshold=self.config.manipulation_wick_threshold,
                manipulation_atr_multiplier=self.config.manipulation_atr_multiplier,
            )

            # Print detailed analysis
            self._printer.print_subsequence_analysis(
                result, self.config.subsequence_threshold_pct
            )
            self._printer.print_subsequence_indices(result, swings.highs, swings.lows)
            self._printer.print_tiebreaker_info(
                result, self.config.tiebreaker_delta_threshold_pct
            )

            direction = result["direction"]
            tiebreaker_inconclusive = result.get("tiebreaker_inconclusive", False)

            self._printer.print_cascade_result(idx, direction, tiebreaker_inconclusive)

            # Handle tiebreaker inconclusive (same as service)
            if tiebreaker_inconclusive:
                print("\n   ⏩ Tiebreaker inconclusive, trying next cascade...")
                continue

            # Check for clear direction (same as service)
            if direction in ("bullish", "bearish"):
                final_direction = direction
                final_raw_highs = swings.highs
                final_raw_lows = swings.lows
                final_reason = result.get("reason", "")
                config_used = cascade_config
                print(
                    f"\n   ✅ CASCADE SUCCESS: Found {direction.upper()} using {cascade_config}"
                )
                break
            elif idx == len(self.cascade_configs) - 1:
                final_direction = "ranged"
                final_raw_highs = swings.highs
                final_raw_lows = swings.lows
                final_reason = result.get("reason", "no config succeeded")
                config_used = cascade_config
                print("\n   ⚠️ CASCADE COMPLETE: All configs returned RANGED")

        # Filter swings based on final direction (reuse service logic)
        if config_used:
            final_df = df.tail(config_used[0])
            final_filtered_highs, final_filtered_lows = (
                self._service._filter_swings_by_direction(
                    final_df, final_raw_highs, final_raw_lows, final_direction
                )
            )
        else:
            final_filtered_highs = final_raw_highs
            final_filtered_lows = final_raw_lows

        # Print final classification
        self._printer.print_final_classification(
            final_direction,
            final_reason,
            config_used,
            final_filtered_highs,
            final_filtered_lows,
        )
        self._printer.print_filtered_swings(
            final_direction, final_filtered_highs, final_filtered_lows, len(df)
        )

        return final_direction, final_filtered_highs, final_filtered_lows, config_used

    # =========================================================================
    # Redis Testing
    # =========================================================================

    async def _test_redis_storage(
        self,
        symbol: str,
        direction: str,
        df: pd.DataFrame,
        filtered_highs: List[Tuple[int, float]],
        filtered_lows: List[Tuple[int, float]],
    ) -> None:
        """Test Redis storage and retrieval."""
        print("\n💾 Testing Redis storage...")

        # Build cascade result for publishing
        cascade_result = CascadeResult(
            direction=direction,
            filtered_highs=filtered_highs,
            filtered_lows=filtered_lows,
            cascade_level=1,
            config_used=[],
            df=df,
        )

        # Publish using service method
        await self._service._publish_direction(symbol, cascade_result)

        # Retrieve and verify
        data = await self._service._redis.get_direction(symbol)
        redis_key = self._service._redis._direction_key(symbol)

        if data:
            ttl = await self._service._redis.client.ttl(redis_key)
            self._printer.print_redis_result(
                True, redis_key, data["direction"], data["timestamp"], ttl
            )
        else:
            self._printer.print_redis_result(False, redis_key, "", "", 0)

    async def _get_service_direction_from_redis(self, symbol: str) -> str:
        """Get current service direction from Redis."""
        try:
            data = await self._service._redis.get_direction(symbol)

            if data:
                return data.get("direction", "unknown")
            return "no_data"
        except Exception as e:
            print(f"   Error reading Redis: {e}")
            return "error"

    # =========================================================================
    # Public Interface
    # =========================================================================

    async def validate_symbol(
        self,
        symbol: str,
        timeframe: str = "4h",
        test_redis: bool = False,
    ) -> ValidationResult:
        """
        Validate direction analysis for a specific symbol.

        Args:
            symbol: Trading symbol to validate
            timeframe: Candle timeframe
            test_redis: Whether to test Redis storage

        Returns:
            ValidationResult with comparison details
        """
        self._printer.print_header(symbol)

        try:
            # Fetch candles using service method
            max_candles = self._service._get_max_candles_required()
            min_candles = self._service._get_min_candles_required()

            print(
                f"📡 Fetching {timeframe} candle data (max: {max_candles} candles)..."
            )
            df = await self._service._fetch_candles(symbol, max_candles)

            if df is None or len(df) < min_candles:
                print(
                    f"❌ Insufficient data (got {len(df) if df is not None else 0}, need {min_candles})"
                )
                return ValidationResult(symbol, "error", "error", False, 0, [])

            print(f"✅ Received {len(df)} candles")

            # Run verbose manual analysis
            manual_direction, filtered_highs, filtered_lows, config_used = (
                self._analyze_with_verbose_output(df, symbol)
            )

            # Get service direction from Redis
            print("\n🔧 Checking DirectionService result in Redis...")
            service_direction = await self._get_service_direction_from_redis(symbol)

            # Print comparison
            self._printer.print_comparison(manual_direction, service_direction)

            # Test Redis if requested
            if test_redis:
                await self._test_redis_storage(
                    symbol, manual_direction, df, filtered_highs, filtered_lows
                )

            return ValidationResult(
                symbol=symbol,
                manual_direction=manual_direction,
                service_direction=service_direction,
                match=(manual_direction == service_direction),
                cascade_level=1 if config_used else 0,
                config_used=config_used or [],
            )

        except Exception as e:
            print(f"❌ Validation failed: {e}")
            import traceback

            traceback.print_exc()
            return ValidationResult(symbol, "error", "error", False, 0, [])

    async def run_validation(
        self,
        symbols: List[str],
        timeframe: str = "4h",
        test_redis: bool = False,
    ) -> List[ValidationResult]:
        """
        Run validation for multiple symbols.

        Args:
            symbols: List of symbols to validate
            timeframe: Candle timeframe
            test_redis: Whether to test Redis storage

        Returns:
            List of ValidationResult for each symbol
        """
        print("🎯 Smart Money Concept - Step 1 Direction Validation")
        print("=" * 80)
        print(f"Symbols: {symbols}")
        print(f"Timeframe: {timeframe}")
        print(f"Redis testing: {test_redis}")

        results = []
        for symbol in symbols:
            result = await self.validate_symbol(symbol, timeframe, test_redis)
            results.append(result)
            print("\n" + "=" * 80)

        # Print summary
        self._print_summary(results)

        return results

    def _print_summary(self, results: List[ValidationResult]) -> None:
        """Print validation summary."""
        print("\n📊 VALIDATION SUMMARY")
        print("=" * 60)

        matched = sum(1 for r in results if r.match)
        total = len(results)

        for r in results:
            status = "✅" if r.match else "⚠️"
            print(
                f"   {status} {r.symbol}: manual={r.manual_direction}, service={r.service_direction}"
            )

        print(f"\n   Total: {matched}/{total} matched")
        print("=" * 60)


# =============================================================================
# Entry Point
# =============================================================================


async def main():
    """Main entry point."""
    load_dotenv()

    parser = argparse.ArgumentParser(
        description="Validate Step 1: Direction Determination"
    )
    parser.add_argument(
        "--symbol",
        "-s",
        action="append",
        required=True,
        help="Symbol to validate (can specify multiple)",
    )
    parser.add_argument(
        "--timeframe",
        "-t",
        default="4h",
        choices=["1m", "5m", "15m", "30m", "1h", "4h", "1d"],
        help="Timeframe for candle data (default: 4h)",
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

    args = parser.parse_args()

    try:
        validator = DirectionValidator(args.config)
        await validator.run_validation(args.symbol, args.timeframe, args.test_redis)
    except Exception as e:
        print(f"❌ Validation failed: {e}")
        import traceback

        traceback.print_exc()
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())

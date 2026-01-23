#!/usr/bin/env python3
"""
Validation script for Smart Money Concept - Step 3: Execution

This script validates the execution service by checking if reversal patterns
are correctly detected in 5-minute candles for symbols within POI zones.
"""

import asyncio
import json
import argparse
import sys
from pathlib import Path

# Add src to path
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

import pandas as pd
import redis.asyncio as redis
from bot.exchange.coindcx_api import CoinDCXAPI
from dotenv import load_dotenv
import os


class ExecutionValidator:
    """Validator for Service C - Execution Service"""

    def __init__(self, config_path: str = "config.yaml"):
        self.config_path = config_path
        self.config = self._load_config()

        # Setup logger
        import logging
        self.logger = logging.getLogger("execution_validator")
        self.logger.setLevel(logging.INFO)

        # Redis configuration
        redis_config = self.config.get("redis", {})
        self.redis_client = redis.Redis(
            host=redis_config.get("host", "localhost"),
            port=redis_config.get("port", 6379),
            db=redis_config.get("db", 0),
            password=redis_config.get("password"),
            decode_responses=True,
        )
        self.key_prefix = redis_config.get("key_prefix", "smc")

        # Setup API
        load_dotenv()
        api_key = os.getenv("COINDCX_API_KEY")
        api_secret = os.getenv("COINDCX_API_SECRET")

        if not api_key or not api_secret:
            raise ValueError("COINDCX_API_KEY and COINDCX_API_SECRET must be set")

        base_url = self.config.get("exchange", {}).get("base_url", "https://api.coindcx.com")
        self.api = CoinDCXAPI(
            api_key=api_key,
            api_secret=api_secret,
            base_url=base_url,
            logger=self.logger,
            use_futures=True,
            config=self.config,
        )

        # Pattern detection parameters (same as service)
        self.wick_ratio_threshold = 0.3  # Wick must be >30% of candle range
        self.respect_tolerance = 0.005  # 0.5% tolerance for wick respect
        self.close_above_threshold = 0.0015  # 0.15% above previous high
        self.pattern_tolerance = 0.002  # 0.2% tolerance for pattern formation

    def _load_config(self) -> dict:
        """Load configuration from YAML file."""
        try:
            import yaml
            with open(self.config_path, 'r') as file:
                return yaml.safe_load(file)
        except Exception as e:
            raise ValueError(f"Failed to load config from {self.config_path}: {e}")

    async def _get_active_symbols(self) -> list:
        """Get symbols with active POI zones."""
        try:
            pattern = f"{self.key_prefix}:liquidation:*"
            keys = await self.redis_client.keys(pattern)

            active_symbols = []
            for key in keys:
                symbol = key.replace(f"{self.key_prefix}:liquidation:", "")
                data = await self.redis_client.get(key)
                if data:
                    try:
                        zone_data = json.loads(data)
                        current_price = zone_data.get("last_price", 0)
                        poi_low = zone_data.get("low", 0)
                        poi_high = zone_data.get("high", 0)

                        if poi_low <= current_price <= poi_high:
                            active_symbols.append((symbol, zone_data))
                    except json.JSONDecodeError:
                        pass

            return active_symbols
        except Exception as e:
            print(f"❌ Error getting active symbols: {e}")
            return []

    def _detect_reversal_pattern_manual(self, df: pd.DataFrame, direction: str) -> dict:
        """
        Manual implementation of reversal pattern detection for validation.

        Returns:
            Dict with pattern analysis results
        """
        result = {
            "has_pattern": False,
            "direction": None,
            "details": {}
        }

        if len(df) < 2:
            result["details"]["error"] = "Insufficient candle data"
            return result

        try:
            # Get last two candles
            prev_candle = df.iloc[-2]
            curr_candle = df.iloc[-1]

            result["details"]["prev_candle"] = {
                "open": float(prev_candle['open']),
                "high": float(prev_candle['high']),
                "low": float(prev_candle['low']),
                "close": float(prev_candle['close'])
            }

            result["details"]["curr_candle"] = {
                "open": float(curr_candle['open']),
                "high": float(curr_candle['high']),
                "low": float(curr_candle['low']),
                "close": float(curr_candle['close'])
            }

            if direction == "bullish":
                # LONG PATTERN validation
                prev_range = prev_candle['high'] - prev_candle['low']
                if prev_range == 0:
                    result["details"]["error"] = "Previous candle has zero range"
                    return result

                prev_upper_wick = prev_candle['high'] - max(prev_candle['open'], prev_candle['close'])
                wick_ratio = prev_upper_wick / prev_range

                result["details"]["wick_analysis"] = {
                    "prev_range": float(prev_range),
                    "upper_wick": float(prev_upper_wick),
                    "wick_ratio": float(wick_ratio),
                    "wick_threshold": self.wick_ratio_threshold
                }

                if wick_ratio < self.wick_ratio_threshold:
                    result["details"]["error"] = f"Upper wick ratio {wick_ratio:.3f} < threshold {self.wick_ratio_threshold}"
                    return result

                # Check wick respect
                wick_50_level = prev_candle['high'] - (prev_upper_wick * 0.5)
                curr_low_respect = curr_candle['low'] < (wick_50_level * (1 - self.respect_tolerance))

                result["details"]["wick_respect"] = {
                    "wick_50_level": float(wick_50_level),
                    "curr_low": float(curr_candle['low']),
                    "respected": not curr_low_respect,
                    "tolerance": self.respect_tolerance
                }

                if curr_low_respect:
                    result["details"]["error"] = "Current candle did not respect wick"
                    return result

                # Check close above threshold
                close_threshold = prev_candle['high'] * (1 + self.close_above_threshold)
                curr_close_above = curr_candle['close'] >= (close_threshold * (1 - self.pattern_tolerance))

                result["details"]["close_analysis"] = {
                    "close_threshold": float(close_threshold),
                    "curr_close": float(curr_candle['close']),
                    "above_threshold": curr_close_above,
                    "tolerance": self.pattern_tolerance
                }

                if not curr_close_above:
                    result["details"]["error"] = "Current candle did not close high enough"
                    return result

                # Pattern detected
                result["has_pattern"] = True
                result["direction"] = "long"

                # Calculate SL/TP
                sl_price = prev_candle['low']
                tp_price = curr_candle['close'] + (curr_candle['close'] - sl_price) * 2.0

                result["details"]["trade_setup"] = {
                    "entry": float(curr_candle['close']),
                    "sl": float(sl_price),
                    "tp": float(tp_price),
                    "rr_ratio": (tp_price - curr_candle['close']) / (curr_candle['close'] - sl_price)
                }

            elif direction == "bearish":
                # SHORT PATTERN validation
                prev_range = prev_candle['high'] - prev_candle['low']
                if prev_range == 0:
                    result["details"]["error"] = "Previous candle has zero range"
                    return result

                prev_lower_wick = min(prev_candle['open'], prev_candle['close']) - prev_candle['low']
                wick_ratio = prev_lower_wick / prev_range

                result["details"]["wick_analysis"] = {
                    "prev_range": float(prev_range),
                    "lower_wick": float(prev_lower_wick),
                    "wick_ratio": float(wick_ratio),
                    "wick_threshold": self.wick_ratio_threshold
                }

                if wick_ratio < self.wick_ratio_threshold:
                    result["details"]["error"] = f"Lower wick ratio {wick_ratio:.3f} < threshold {self.wick_ratio_threshold}"
                    return result

                # Check wick respect
                wick_50_level = prev_candle['low'] + (prev_lower_wick * 0.5)
                curr_high_respect = curr_candle['high'] > (wick_50_level * (1 + self.respect_tolerance))

                result["details"]["wick_respect"] = {
                    "wick_50_level": float(wick_50_level),
                    "curr_high": float(curr_candle['high']),
                    "respected": not curr_high_respect,
                    "tolerance": self.respect_tolerance
                }

                if curr_high_respect:
                    result["details"]["error"] = "Current candle did not respect wick"
                    return result

                # Check close below threshold
                close_threshold = prev_candle['low'] * (1 - self.close_above_threshold)
                curr_close_below = curr_candle['close'] <= (close_threshold * (1 + self.pattern_tolerance))

                result["details"]["close_analysis"] = {
                    "close_threshold": float(close_threshold),
                    "curr_close": float(curr_candle['close']),
                    "below_threshold": curr_close_below,
                    "tolerance": self.pattern_tolerance
                }

                if not curr_close_below:
                    result["details"]["error"] = "Current candle did not close low enough"
                    return result

                # Pattern detected
                result["has_pattern"] = True
                result["direction"] = "short"

                # Calculate SL/TP
                sl_price = prev_candle['high']
                tp_price = curr_candle['close'] - (sl_price - curr_candle['close']) * 2.0

                result["details"]["trade_setup"] = {
                    "entry": float(curr_candle['close']),
                    "sl": float(sl_price),
                    "tp": float(tp_price),
                    "rr_ratio": (curr_candle['close'] - tp_price) / (sl_price - curr_candle['close'])
                }

            else:
                result["details"]["error"] = f"Invalid direction: {direction}"

        except Exception as e:
            result["details"]["error"] = f"Analysis error: {str(e)}"

        return result

    async def validate_symbol(self, symbol: str, direction: str, zone_data: dict, test_redis: bool = False):
        """
        Validate execution patterns for a single symbol.

        Args:
            symbol: Trading symbol
            direction: Market direction from Service A
            zone_data: POI zone data from Service B
            test_redis: Whether to test Redis data persistence
        """
        print(f"\n🚀 Validating Execution for {symbol}")
        print("=" * 60)

        try:
            # Fetch 5-minute candle data
            print("📡 Fetching 5m candle data...")
            df = await self.api.get_klines(
                pair=symbol,
                interval="5m",
                limit=20
            )

            if df is None or len(df) < 20:
                print(f"❌ Insufficient data: {len(df) if df is not None else 0} candles")
                return

            print("✅ Received 20 candles")

            # Show POI zone info
            poi_low = zone_data.get("low", 0)
            poi_high = zone_data.get("high", 0)
            current_price = zone_data.get("last_price", 0)

            print("📍 POI Zone Information:")
            print(".4f")
            print(".4f")
            print(".4f")
            print(f"   Direction: {direction.upper()}")

            # Manual pattern analysis
            print("\n🔍 Manual Pattern Analysis:")
            manual_result = self._detect_reversal_pattern_manual(df, direction)

            if manual_result["has_pattern"]:
                print(f"✅ PATTERN DETECTED: {manual_result['direction'].upper()}")

                trade_setup = manual_result["details"]["trade_setup"]
                print("📊 Trade Setup:")
                print(".4f")
                print(".4f")
                print(".4f")
                print(".2f")
            else:
                print("❌ No pattern detected")
                error = manual_result["details"].get("error", "Unknown error")
                print(f"   Reason: {error}")

            # Show recent candles
            print("\n📊 Recent 5-minute candles (last 3):")
            for i in range(max(0, len(df)-3), len(df)):
                candle = df.iloc[i]
                print(".4f")
            # Test Service C logic (if available)
            try:
                from bot.services.smart_money.service_c_execution import ExecutionService

                service = ExecutionService()
                # We can't easily test the full service without mocking,
                # but we can validate the pattern detection logic

                print("\n🔧 Service C Pattern Detection:")
                # The service uses the same logic, so results should match
                service_pattern = service._detect_reversal_pattern(df, direction)

                if service_pattern:
                    print(f"✅ Service agrees: {service_pattern['direction'].upper()} pattern")
                    print(".4f")
                else:
                    print("❌ Service: No pattern detected")

                if manual_result["has_pattern"] == bool(service_pattern):
                    print("✅ Results match!")
                else:
                    print("⚠️ Results differ between manual and service")

            except ImportError:
                print("⚠️ Could not import ExecutionService for comparison")

        except Exception as e:
            print(f"❌ Error during validation: {e}")

    async def run_validation(self, symbols: list = None, test_redis: bool = False):
        """Run validation for active symbols."""
        print("🎯 Smart Money Concept - Step 3 Execution Validation")
        print("=" * 80)

        try:
            # Get active symbols with POI zones
            active_symbols = await self._get_active_symbols()

            if not active_symbols:
                print("❌ No symbols with active POI zones found")
                print("   Make sure Service A and Service B are running")
                return

            print(f"📊 Found {len(active_symbols)} symbols with active POI zones:")
            for symbol, zone_data in active_symbols[:10]:  # Show first 10
                direction_data = zone_data.get("direction", {})
                direction = direction_data.get("direction", "unknown") if isinstance(direction_data, dict) else direction_data
                print(f"   • {symbol} ({direction.upper()})")

            if len(active_symbols) > 10:
                print(f"   ... and {len(active_symbols) - 10} more")

            # Validate specified symbols or all active ones
            if symbols:
                symbols_to_validate = [(s, next((data for sym, data in active_symbols if sym == s), None))
                                     for s in symbols]
                symbols_to_validate = [(s, d) for s, d in symbols_to_validate if d is not None]
            else:
                symbols_to_validate = active_symbols[:5]  # Validate first 5 by default

            print(f"\n🔍 Validating {len(symbols_to_validate)} symbol(s)...")

            for symbol, zone_data in symbols_to_validate:
                direction_data = zone_data.get("direction", {})
                direction = direction_data.get("direction", "unknown") if isinstance(direction_data, dict) else direction_data
                await self.validate_symbol(symbol, direction, zone_data, test_redis)

            print("\n✅ Validation complete!")
            print(f"   Processed {len(symbols_to_validate)} symbols")

        except Exception as e:
            print(f"❌ Validation failed: {e}")


async def main():
    """Main entry point."""
    parser = argparse.ArgumentParser(description="Validate Smart Money Concept - Step 3: Execution")
    parser.add_argument("--symbol", nargs="*", help="Specific symbols to validate")
    parser.add_argument("--config", default="config.yaml", help="Path to config file")
    parser.add_argument("--test-redis", action="store_true", help="Test Redis data persistence")

    args = parser.parse_args()

    validator = ExecutionValidator(config_path=args.config)
    await validator.run_validation(symbols=args.symbol, test_redis=args.test_redis)


if __name__ == "__main__":
    asyncio.run(main())
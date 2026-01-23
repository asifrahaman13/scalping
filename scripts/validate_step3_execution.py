#!/usr/bin/env python3
"""
Validation script for Smart Money Concept - Step 3: Execution

This script validates the execution service by checking if reversal patterns
are correctly detected in 5-minute candles for symbols within POI zones.

2-Candle Reversal patterns with 5-candle lookback:
- Looks back at last 5 candles (excluding latest) for pattern formation
- Checks all 2-candle combinations within the lookback period
- Bullish market → Bearish rejection candle → Bullish confirmation candle (LONG)
- Bearish market → Bullish rejection candle → Bearish confirmation candle (SHORT)

Continuation patterns trade WITH the trend:
- Bullish market → LONG entries (continuation of uptrend)
- Bearish market → SHORT entries (continuation of downtrend)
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

    def _check_reversal_pattern_manual(self, candle_a, candle_b, direction: str, details_dict: dict) -> dict:
        """Check if two specific candles form a valid reversal pattern (helper for validation)"""
        result = {"has_pattern": False, "direction": None}

        if direction == "bullish":
            # BULLISH REVERSAL validation: Bearish rejection → Bullish confirmation

            # Step 1: Candle A should be bearish with significant lower wick
            if candle_a['close'] >= candle_a['open']:
                details_dict["validation"] = "Failed: Candle A not bearish"
                return result

            candle_a_range = candle_a['high'] - candle_a['low']
            if candle_a_range == 0:
                details_dict["validation"] = "Failed: Candle A has zero range"
                return result

            candle_a_lower_wick = min(candle_a['open'], candle_a['close']) - candle_a['low']
            lower_wick_ratio = candle_a_lower_wick / candle_a_range

            details_dict["wick_analysis"] = {
                "candle_a_range": float(candle_a_range),
                "lower_wick": float(candle_a_lower_wick),
                "lower_wick_ratio": float(lower_wick_ratio),
                "threshold": 0.3
            }

            if lower_wick_ratio < 0.3:
                details_dict["validation"] = f"Failed: Insufficient lower wick ({lower_wick_ratio:.2f} < 0.3)"
                return result

            # Step 2: Candle B should respect 50% of the lower wick
            wick_50_level = candle_a['low'] + (candle_a_lower_wick * 0.5)
            respected = candle_b['low'] >= wick_50_level * 0.995

            details_dict["wick_respect"] = {
                "wick_50_level": float(wick_50_level),
                "candle_b_low": float(candle_b['low']),
                "respected": respected
            }

            if not respected:
                details_dict["validation"] = f"Failed: Candle B didn't respect wick (low: {candle_b['low']:.4f} < {wick_50_level:.4f})"
                return result

            # Step 3: Candle B should be strong bullish candle closing 0.15% above Candle A's high
            if candle_b['close'] <= candle_b['open']:
                details_dict["validation"] = "Failed: Candle B not bullish"
                return result

            confirmation_level = candle_a['high'] * 1.0015
            if candle_b['close'] <= confirmation_level:
                details_dict["validation"] = f"Failed: Candle B didn't close 0.15% above A high ({candle_b['close']:.4f} <= {confirmation_level:.4f})"
                return result

            # Pattern detected - LONG entry
            result["has_pattern"] = True
            result["direction"] = "long"
            details_dict["validation"] = "Success: Bullish reversal pattern detected"
            result["trade_setup"] = {
                "entry": float(candle_b['close']),
                "sl": float(candle_a['low']),
                "tp": float(candle_b['close']) + (float(candle_b['close']) - float(candle_a['low'])) * 2.0,
                "rr_ratio": ((float(candle_b['close']) + (float(candle_b['close']) - float(candle_a['low'])) * 2.0) - float(candle_b['close'])) / (float(candle_b['close']) - float(candle_a['low']))
            }

        elif direction == "bearish":
            # BEARISH REVERSAL validation: Bullish rejection → Bearish confirmation

            # Step 1: Candle A should be bullish with significant upper wick
            if candle_a['close'] <= candle_a['open']:
                details_dict["validation"] = "Failed: Candle A not bullish"
                return result

            candle_a_range = candle_a['high'] - candle_a['low']
            if candle_a_range == 0:
                details_dict["validation"] = "Failed: Candle A has zero range"
                return result

            candle_a_upper_wick = candle_a['high'] - max(candle_a['open'], candle_a['close'])
            upper_wick_ratio = candle_a_upper_wick / candle_a_range

            details_dict["wick_analysis"] = {
                "candle_a_range": float(candle_a_range),
                "upper_wick": float(candle_a_upper_wick),
                "upper_wick_ratio": float(upper_wick_ratio),
                "threshold": 0.3
            }

            if upper_wick_ratio < 0.3:
                details_dict["validation"] = f"Failed: Insufficient upper wick ({upper_wick_ratio:.2f} < 0.3)"
                return result

            # Step 2: Candle B should respect 50% of the upper wick
            wick_50_level = candle_a['high'] - (candle_a_upper_wick * 0.5)
            respected = candle_b['high'] <= wick_50_level * 1.005

            details_dict["wick_respect"] = {
                "wick_50_level": float(wick_50_level),
                "candle_b_high": float(candle_b['high']),
                "respected": respected
            }

            if not respected:
                details_dict["validation"] = f"Failed: Candle B didn't respect wick (high: {candle_b['high']:.4f} > {wick_50_level:.4f})"
                return result

            # Step 3: Candle B should be strong bearish candle closing 0.15% below Candle A's low
            if candle_b['close'] >= candle_b['open']:
                details_dict["validation"] = "Failed: Candle B not bearish"
                return result

            confirmation_level = candle_a['low'] * 0.9985
            if candle_b['close'] >= confirmation_level:
                details_dict["validation"] = f"Failed: Candle B didn't close 0.15% below A low ({candle_b['close']:.4f} >= {confirmation_level:.4f})"
                return result

            # Pattern detected - SHORT entry
            result["has_pattern"] = True
            result["direction"] = "short"
            details_dict["validation"] = "Success: Bearish reversal pattern detected"
            result["trade_setup"] = {
                "entry": float(candle_b['close']),
                "sl": float(candle_a['high']),
                "tp": float(candle_b['close']) - (float(candle_a['high']) - float(candle_b['close'])) * 2.0,
                "rr_ratio": (float(candle_b['close']) - (float(candle_b['close']) - (float(candle_a['high']) - float(candle_b['close'])) * 2.0)) / (float(candle_a['high']) - float(candle_b['close']))
            }

        return result

    def _detect_reversal_pattern_manual(self, df: pd.DataFrame, direction: str) -> dict:
        """
        Manual implementation of reversal pattern detection for validation.
        Tests 3-candle reversal patterns at POI zones.

        Returns:
            Dict with pattern analysis results
        """
        result = {
            "has_pattern": False,
            "direction": None,
            "details": {}
        }

        if len(df) < 6:
            result["details"]["error"] = "Need at least 6 candles for 5-candle lookback"
            return result

        try:
            # Look back at last 5 candles (excluding latest) for pattern formation
            lookback_candles = df.iloc[-6:-1]  # Last 5 candles excluding absolute latest

            result["details"]["lookback_info"] = {
                "total_candles": len(df),
                "lookback_range": f"{lookback_candles.index[0]} to {lookback_candles.index[-1]}",
                "candles_checked": len(lookback_candles)
            }

            # Check for pattern in sliding windows within the lookback period
            for i in range(len(lookback_candles) - 1):
                candle_a = lookback_candles.iloc[i]
                candle_b = lookback_candles.iloc[i + 1]

                result["details"][f"candle_pair_{i}"] = {
                    "position": i,
                    "candle_a": {
                        "timestamp": str(candle_a.name),
                        "open": float(candle_a['open']),
                        "high": float(candle_a['high']),
                        "low": float(candle_a['low']),
                        "close": float(candle_a['close'])
                    },
                    "candle_b": {
                        "timestamp": str(candle_b.name),
                        "open": float(candle_b['open']),
                        "high": float(candle_b['high']),
                        "low": float(candle_b['low']),
                        "close": float(candle_b['close'])
                    }
                }

                pattern_result = self._check_reversal_pattern_manual(candle_a, candle_b, direction, result["details"][f"candle_pair_{i}"])
                if pattern_result["has_pattern"]:
                    result.update(pattern_result)
                    return result

            # No pattern found in lookback period
            result["details"]["validation"] = "No reversal pattern found in last 5 candles"
            return result

            if direction == "bullish":
                # BULLISH REVERSAL validation: Bearish rejection → Bullish confirmation (2-candle)
                result["details"]["pattern_type"] = "Bullish Reversal (LONG)"

                # Step 1: Candle A should be bearish with significant lower wick
                if candle_a['close'] >= candle_a['open']:
                    result["details"]["validation"] = "Failed: Candle A not bearish"
                    return result

                candle_a_range = candle_a['high'] - candle_a['low']
                if candle_a_range == 0:
                    result["details"]["validation"] = "Failed: Candle A has zero range"
                    return result

                candle_a_lower_wick = min(candle_a['open'], candle_a['close']) - candle_a['low']
                lower_wick_ratio = candle_a_lower_wick / candle_a_range

                result["details"]["wick_analysis"] = {
                    "candle_a_range": float(candle_a_range),
                    "lower_wick": float(candle_a_lower_wick),
                    "lower_wick_ratio": float(lower_wick_ratio),
                    "threshold": 0.3
                }

                if lower_wick_ratio < 0.3:
                    result["details"]["validation"] = f"Failed: Insufficient lower wick ({lower_wick_ratio:.2f} < 0.3)"
                    return result

                # Step 2: Candle B should respect 50% of the lower wick
                wick_50_level = candle_a['low'] + (candle_a_lower_wick * 0.5)
                respected = candle_b['low'] >= wick_50_level * 0.995

                result["details"]["wick_respect"] = {
                    "wick_50_level": float(wick_50_level),
                    "candle_b_low": float(candle_b['low']),
                    "respected": respected
                }

                if not respected:
                    result["details"]["validation"] = f"Failed: Candle B didn't respect wick (low: {candle_b['low']:.4f} < {wick_50_level:.4f})"
                    return result

                # Step 3: Candle B should be strong bullish candle closing 0.15% above Candle A's high
                if candle_b['close'] <= candle_b['open']:
                    result["details"]["validation"] = "Failed: Candle B not bullish"
                    return result

                confirmation_level = candle_a['high'] * 1.0015
                if candle_b['close'] <= confirmation_level:
                    result["details"]["validation"] = f"Failed: Candle B didn't close 0.15% above A high ({candle_b['close']:.4f} <= {confirmation_level:.4f})"
                    return result

                # Pattern detected - LONG entry
                entry_price = float(candle_b['close'])
                sl_price = float(candle_a['low'])  # SL at rejection low
                sl_distance = entry_price - sl_price
                tp_price = entry_price + (sl_distance * 2.0)

                result["has_pattern"] = True
                result["direction"] = "long"
                result["details"]["validation"] = "Success: Bullish reversal pattern detected"
                result["details"]["trade_setup"] = {
                    "entry": entry_price,
                    "sl": sl_price,
                    "tp": tp_price,
                    "rr_ratio": (tp_price - entry_price) / sl_distance if sl_distance > 0 else 0
                }

            elif direction == "bearish":
                # BEARISH REVERSAL validation: Bullish rejection → Bearish confirmation (2-candle)
                result["details"]["pattern_type"] = "Bearish Reversal (SHORT)"

                # Step 1: Candle A should be bullish with significant upper wick
                if candle_a['close'] <= candle_a['open']:
                    result["details"]["validation"] = "Failed: Candle A not bullish"
                    return result

                candle_a_range = candle_a['high'] - candle_a['low']
                if candle_a_range == 0:
                    result["details"]["validation"] = "Failed: Candle A has zero range"
                    return result

                candle_a_upper_wick = candle_a['high'] - max(candle_a['open'], candle_a['close'])
                upper_wick_ratio = candle_a_upper_wick / candle_a_range

                result["details"]["wick_analysis"] = {
                    "candle_a_range": float(candle_a_range),
                    "upper_wick": float(candle_a_upper_wick),
                    "upper_wick_ratio": float(upper_wick_ratio),
                    "threshold": 0.3
                }

                if upper_wick_ratio < 0.3:
                    result["details"]["validation"] = f"Failed: Insufficient upper wick ({upper_wick_ratio:.2f} < 0.3)"
                    return result

                # Step 2: Candle B should respect 50% of the upper wick
                wick_50_level = candle_a['high'] - (candle_a_upper_wick * 0.5)
                respected = candle_b['high'] <= wick_50_level * 1.005

                result["details"]["wick_respect"] = {
                    "wick_50_level": float(wick_50_level),
                    "candle_b_high": float(candle_b['high']),
                    "respected": respected
                }

                if not respected:
                    result["details"]["validation"] = f"Failed: Candle B didn't respect wick (high: {candle_b['high']:.4f} > {wick_50_level:.4f})"
                    return result

                # Step 3: Candle B should be strong bearish candle closing 0.15% below Candle A's low
                if candle_b['close'] >= candle_b['open']:
                    result["details"]["validation"] = "Failed: Candle B not bearish"
                    return result

                confirmation_level = candle_a['low'] * 0.9985
                if candle_b['close'] >= confirmation_level:
                    result["details"]["validation"] = f"Failed: Candle B didn't close 0.15% below A low ({candle_b['close']:.4f} >= {confirmation_level:.4f})"
                    return result

                # Pattern detected - SHORT entry
                entry_price = float(candle_b['close'])
                sl_price = float(candle_a['high'])  # SL at rejection high
                sl_distance = sl_price - entry_price
                tp_price = entry_price - (sl_distance * 2.0)

                result["has_pattern"] = True
                result["direction"] = "short"
                result["details"]["validation"] = "Success: Bearish reversal pattern detected"
                result["details"]["trade_setup"] = {
                    "entry": entry_price,
                    "sl": sl_price,
                    "tp": tp_price,
                    "rr_ratio": (entry_price - tp_price) / sl_distance if sl_distance > 0 else 0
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
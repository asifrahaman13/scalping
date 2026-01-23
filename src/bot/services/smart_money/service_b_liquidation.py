"""
Service B: Liquidation Zone Service
Smart Money Concept - Step 2

Identifies liquidation zones and areas of interest based on direction from Service A.
Reads direction data from Redis and finds price ranges where smart money might place orders.

For bullish direction: Finds support levels where price might bounce
For bearish direction: Finds resistance levels where price might reject

This service continuously monitors direction data and publishes liquidation zone data to Redis.
"""

import asyncio
import json
import os
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Tuple
import pandas as pd
import redis.asyncio as redis
import yaml

# Add src to path
sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from bot.core.logger import setup_logger
from bot.exchange.coindcx_api import CoinDCXAPI


class LiquidationService:
    """
    Service B: Liquidation Zone Identification

    Analyzes recent price action to identify liquidation zones based on market direction:
    - Bullish direction: Finds support levels (potential bounce zones)
    - Bearish direction: Finds resistance levels (potential rejection zones)
    - Ranged direction: Skips analysis (no clear directional bias)
    """

    def __init__(self, config_path: str = "config.yaml"):
        """Initialize the Liquidation Service."""
        self.config_path = config_path
        self.config = self._load_config()

        # Setup logger
        log_config = self.config.get("logging", {})
        self.logger = setup_logger(
            name="service_b_liquidation",
            log_level=log_config.get("level", "INFO"),
            log_file="logs/service_b_liquidation.log",
        )

        # Redis configuration
        redis_config = self.config.get("redis", {})
        self.redis_client = redis.Redis(
            host=redis_config.get("host", "localhost"),
            port=redis_config.get("port", 6379),
            db=redis_config.get("db", 0),
            password=redis_config.get("password"),
            decode_responses=True
        )

        # Service configuration
        self.key_prefix = redis_config.get("key_prefix", "smc")
        self.liquidation_ttl = redis_config.get("liquidation_ttl", 600)  # 10 minutes
        self.analysis_interval_seconds = redis_config.get("analysis_interval_seconds", 600)  # Same as Service A

        # Market configuration
        market_config = self.config.get("market", {})
        self.symbols = market_config.get("symbols", ["BTCUSDT"])
        self.timeframe = "1h"  # Same timeframe as direction analysis

        # Liquidation zone parameters
        self.lookback_candles = 20  # Candles to analyze for liquidation zones
        self.min_zone_size_percent = 0.001  # Minimum zone size (0.1%)
        self.max_zone_size_percent = 0.05   # Maximum zone size (5%)

        # API setup (for data fetching)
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

        self.logger.info("🚀 Liquidation Service (Service B) initialized")
        self.logger.info(f"   Timeframe: {self.timeframe}")
        self.logger.info(f"   Symbols: {len(self.symbols)}")
        self.logger.info(f"   Redis TTL: {self.liquidation_ttl}s")
        self.logger.info(f"   Analysis: 70 candles (latest)")

    def _load_config(self) -> dict:
        """Load configuration from YAML file."""
        try:
            with open(self.config_path, 'r') as file:
                return yaml.safe_load(file)
        except Exception as e:
            raise ValueError(f"Failed to load config from {self.config_path}: {e}")

    def _get_direction_key(self, symbol: str) -> str:
        """Generate Redis key for direction data."""
        return f"{self.key_prefix}:direction:{symbol}"

    def _get_liquidation_key(self, symbol: str) -> str:
        """Generate Redis key for liquidation zone data."""
        return f"{self.key_prefix}:liquidation:{symbol}"

    async def _get_direction_data(self, symbol: str) -> Optional[dict]:
        """Get direction data from Redis (Service A output)."""
        try:
            key = self._get_direction_key(symbol)
            data = await self.redis_client.get(key)
            if data:
                return json.loads(data)
            return None
        except Exception as e:
            self.logger.error(f"[{symbol}] Error getting direction data: {e}")
            return None

    def _find_impulse_origin_candle(self, df: pd.DataFrame, direction: str) -> pd.Series | None:
        """Find the liquidation zone candle using wick rejection pattern.

        Bearish Direction Algorithm:
        1. Find recent candle with significant upper wick (>30% of range) - swing high attempt
        2. Check if next candle respects 50% of that wick (doesn't break above it)
        3. Check if next candle closes below the entire wick
        4. That next candle becomes the bearish POI (liquidation zone)

        Bullish Direction Algorithm:
        1. Find recent candle with significant lower wick (>30% of range) - swing low attempt
        2. Check if next candle respects 50% of that wick (doesn't break below it)
        3. Check if next candle closes above the entire wick
        4. That next candle becomes the bullish POI (liquidation zone)
        """
        if len(df) < 5:
            return None

        try:
            # Look at the most recent 15 candles
            recent_candles = df.tail(15)

            if direction == "bearish":
                # For bearish: Find swing high with wick rejection pattern
                for i in range(len(recent_candles) - 1):  # Need next candle to check
                    current_candle = recent_candles.iloc[i]
                    next_candle = recent_candles.iloc[i + 1]

                    # Check if current candle has significant upper wick (swing high attempt)
                    body_high = max(current_candle['open'], current_candle['close'])
                    upper_wick = current_candle['high'] - body_high

                    # Upper wick should be significant (>30% of total range)
                    total_range = current_candle['high'] - current_candle['low']
                    if total_range == 0:
                        continue

                    wick_ratio = upper_wick / total_range
                    if wick_ratio < 0.3:  # Not enough upper wick
                        continue

                    # Check if next candle respects the wick (bearish rejection)
                    wick_50_level = current_candle['high'] - (upper_wick * 0.5)  # 50% of wick from high

                    # Next candle should not break above 50% of wick
                    if next_candle['high'] > wick_50_level:
                        continue

                    # Next candle should close below the entire wick
                    if next_candle['close'] >= current_candle['high']:
                        continue

                    # The POI candle itself should be bearish (close < open)
                    if next_candle['close'] >= next_candle['open']:
                        continue

                    # This next candle is our bearish POI (significant bearish candle)
                    return next_candle

            elif direction == "bullish":
                # For bullish: Find swing low with wick rejection pattern
                for i in range(len(recent_candles) - 1):  # Need next candle to check
                    current_candle = recent_candles.iloc[i]
                    next_candle = recent_candles.iloc[i + 1]

                    # Check if current candle has significant lower wick (swing low attempt)
                    body_low = min(current_candle['open'], current_candle['close'])
                    lower_wick = body_low - current_candle['low']

                    # Lower wick should be significant (>30% of total range)
                    total_range = current_candle['high'] - current_candle['low']
                    if total_range == 0:
                        continue

                    wick_ratio = lower_wick / total_range
                    if wick_ratio < 0.3:  # Not enough lower wick
                        continue

                    # Check if next candle respects the wick (bullish rejection)
                    wick_50_level = current_candle['low'] + (lower_wick * 0.5)  # 50% of wick from low

                    # Next candle should not break below 50% of wick
                    if next_candle['low'] < wick_50_level:
                        continue

                    # Next candle should close above the entire wick
                    if next_candle['close'] <= current_candle['low']:
                        continue

                    # This next candle is our bullish POI (significant bullish candle)
                    return next_candle

        except Exception as e:
            self.logger.debug(f"Error finding wick rejection POI: {e}")
            return None

        return None  # No wick rejection pattern found

    def _find_liquidation_zone(self, df: pd.DataFrame, direction: str, symbol: str,
                              min_zone_percent: float = 0.001, max_zone_percent: float = 0.05) -> Optional[Dict]:
        """
        Find liquidation zone based on direction and recent price action.

        Bullish direction: Find recent lows where price might bounce (support)
        Bearish direction: Find recent highs where price might reject (resistance)

        Args:
            df: DataFrame with OHLCV data
            direction: "bullish" or "bearish"
            symbol: Trading symbol

        Returns:
            Dict with liquidation zone data or None
        """
        if len(df) < 5:
            self.logger.debug(f"[{symbol}] Insufficient data for liquidation analysis: {len(df)} candles")
            return None

        try:
            # Find the impulse origin candle (last candle opposite to trend before impulse leg)
            origin_candle = self._find_impulse_origin_candle(df, direction)

            if origin_candle is None:
                self.logger.debug(f"[{symbol}] No impulse origin candle found for {direction} direction")
                return None

            # POI (Point of Interest) is the origin candle's high/low range
            zone_low = origin_candle['low']
            zone_high = origin_candle['high']

            if direction == "bullish":
                zone_type = "support"  # Bullish bounce off this level
            elif direction == "bearish":  # bearish
                zone_type = "resistance"  # Bearish rejection off this level

            else:
                # Ranged direction - no clear liquidation zone
                return None

            # Add 0.02% tolerance as specified
            tolerance = 0.0002  # 0.02%
            zone_low = zone_low * (1 - tolerance)
            zone_high = zone_high * (1 + tolerance)

            # Validate zone makes sense
            if zone_high <= zone_low:
                self.logger.debug(f"[{symbol}] Invalid zone: high={zone_high} <= low={zone_low}")
                return None

            zone_size_percent = ((zone_high - zone_low) / ((zone_high + zone_low) / 2)) * 100

            liquidation_zone = {
                "low": float(zone_low),
                "high": float(zone_high),
                "type": zone_type,
                "size_percent": round(zone_size_percent, 4),
                "direction": direction,
                "confidence": 0.8,  # Higher confidence for break of structure
                "candles_analyzed": len(df),
                "last_price": float(df.iloc[-1]['close']),
                "origin_candle": {
                    "timestamp": str(origin_candle.name) if hasattr(origin_candle.name, 'isoformat') else str(origin_candle.name),
                    "open": float(origin_candle['open']),
                    "high": float(origin_candle['high']),
                    "low": float(origin_candle['low']),
                    "close": float(origin_candle['close']),
                    "volume": float(origin_candle['volume'])
                }
            }

            self.logger.debug(
                f"[{symbol}] Found {zone_type} zone from latest liquidity grab candle: "
                f"[{zone_low:.4f}, {zone_high:.4f}] ({zone_size_percent:.2f}%) "
                f"for {direction} direction"
            )

            return liquidation_zone

        except Exception as e:
            self.logger.error(f"[{symbol}] Error finding liquidation zone: {e}")
            return None

    def _should_update_zone(self, existing_zone: Optional[dict], new_zone: dict, symbol: str) -> bool:
        """
        Determine if we should update the existing liquidation zone.

        Updates if:
        - No existing zone
        - Direction changed
        - New zone is significantly different (>2% price difference)
        """
        if not existing_zone:
            return True

        # Check if direction changed
        if existing_zone.get('direction') != new_zone.get('direction'):
            self.logger.debug(f"[{symbol}] Direction changed, updating zone")
            return True

        # Check if zone moved significantly
        existing_mid = (existing_zone['low'] + existing_zone['high']) / 2
        new_mid = (new_zone['low'] + new_zone['high']) / 2
        price_diff = abs(new_mid - existing_mid) / existing_mid

        if price_diff > 0.02:  # 2% price difference
            self.logger.debug(f"[{symbol}] Zone moved significantly ({price_diff:.1%}), updating")
            return True

        return False

    async def _publish_liquidation_data(self, symbol: str, direction_data: dict, liquidation_zone: dict) -> None:
        """
        Publish liquidation zone data to Redis for Service C to consume.

        Args:
            symbol: Trading symbol
            direction_data: Direction data from Service A
            liquidation_zone: Liquidation zone data
        """
        try:
            # Prepare liquidation data
            liquidation_data = {
                "symbol": symbol,
                "direction": direction_data,
                "liquidation_zone": liquidation_zone,
                "timestamp": datetime.now().isoformat(),
                "timeframe": self.timeframe,
                "service_version": "B_v1.0"
            }

            # Publish to Redis
            redis_key = self._get_liquidation_key(symbol)
            await self.redis_client.setex(
                redis_key,
                self.liquidation_ttl,
                json.dumps(liquidation_data)
            )

            zone_type = liquidation_zone['type']
            zone_low = liquidation_zone['low']
            zone_high = liquidation_zone['high']

            self.logger.info(
                f"📤 [{symbol}] Published {zone_type} zone: "
                f"[{zone_low:.4f}, {zone_high:.4f}] for {direction_data['direction']} direction "
                f"(TTL: {self.liquidation_ttl}s)"
            )

        except Exception as e:
            self.logger.error(f"[{symbol}] Error publishing liquidation data: {e}")

    async def _analyze_symbol(self, symbol: str) -> None:
        """
        Analyze liquidation zones for a single symbol.

        Args:
            symbol: Trading symbol to analyze
        """
        try:
            # Get direction data from Service A
            direction_data = await self._get_direction_data(symbol)
            if not direction_data:
                self.logger.debug(f"[{symbol}] No direction data available, skipping")
                return

            direction = direction_data.get('direction', 'ranged')
            if direction == 'ranged':
                self.logger.debug(f"[{symbol}] Ranged direction, skipping liquidation analysis")
                return

            self.logger.debug(f"[{symbol}] Analyzing {direction} direction for liquidation zones")

            # Fetch candle data - use only latest 70 candles for liquidation analysis
            df = await self.api.get_klines(
                pair=symbol,
                interval=self.timeframe,
                limit=70  # Use only latest 70 candles for liquidation zone analysis
            )

            if df is None or len(df) < 5:
                self.logger.warning(f"[{symbol}] Insufficient candle data for liquidation analysis")
                return

            # Find liquidation zone
            liquidation_zone = self._find_liquidation_zone(df, direction, symbol,
                                                          self.min_zone_size_percent, self.max_zone_size_percent)
            if not liquidation_zone:
                self.logger.debug(f"[{symbol}] No liquidation zone found")
                return

            # Check if we should update existing zone
            existing_key = self._get_liquidation_key(symbol)
            existing_data = await self.redis_client.get(existing_key)
            existing_zone = None
            if existing_data:
                try:
                    existing_data = json.loads(existing_data)
                    existing_zone = existing_data.get('liquidation_zone')
                except:
                    pass

            if self._should_update_zone(existing_zone, liquidation_zone, symbol):
                await self._publish_liquidation_data(symbol, direction_data, liquidation_zone)
            else:
                self.logger.debug(f"[{symbol}] Zone unchanged, not updating")

        except Exception as e:
            self.logger.error(f"[{symbol}] Error in liquidation analysis: {e}")

    async def run_analysis_cycle(self) -> None:
        """Run one complete analysis cycle for all symbols."""
        self.logger.info(f"🔄 Starting liquidation analysis cycle for {len(self.symbols)} symbols")

        start_time = time.time()

        # Analyze all symbols concurrently
        tasks = [self._analyze_symbol(symbol) for symbol in self.symbols]
        await asyncio.gather(*tasks, return_exceptions=True)

        cycle_time = time.time() - start_time
        self.logger.info(f"✅ Liquidation analysis cycle completed in {cycle_time:.2f} seconds")
    async def run_service(self, interval_seconds: Optional[int] = None) -> None:
        """
        Run the liquidation service continuously.

        Args:
            interval_seconds: Seconds between analysis cycles (uses config if None)
        """
        # Use configured interval if none provided
        if interval_seconds is None:
            interval_seconds = self.analysis_interval_seconds

        # Ensure interval_seconds is a valid integer
        try:
            interval_seconds = int(interval_seconds) if interval_seconds is not None else 600
        except (ValueError, TypeError):
            interval_seconds = 600
            self.logger.warning("⚠️  Invalid interval value, using fallback: 600 seconds (10 minutes)")

        self.logger.info("🎯 Starting Liquidation Service (Service B) - Zone Analysis")
        self.logger.info(f"   Analysis interval: {interval_seconds} seconds ({interval_seconds//60} minutes)")
        self.logger.info("=" * 80)

        while True:
            try:
                await self.run_analysis_cycle()
                await asyncio.sleep(interval_seconds)

            except KeyboardInterrupt:
                self.logger.info("🛑 Liquidation Service stopped by user")
                break
            except Exception as e:
                self.logger.error(f"❌ Liquidation Service error: {e}")
                await asyncio.sleep(10)  # Brief pause before retry


async def main():
    """Main entry point for Service B."""
    try:
        service = LiquidationService()
        await service.run_service()
    except Exception as e:
        print(f"Failed to start Liquidation Service: {e}")
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
"""
Service A: Direction Determination Service
Smart Money Concept - Step 1

Analyzes 1-hour candles to determine market structure direction.
Returns: bullish, bearish, or ranged

This service continuously monitors market structure and publishes direction
data to Redis for Service B to consume.
"""

import asyncio
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Optional
import pandas as pd
import redis.asyncio as redis
import yaml
from dotenv import load_dotenv

# Add src to path
sys.path.insert(0, str(Path(__file__).parent.parent.parent.parent))

# Load environment variables from project root .env file
# When running from src/, project root is two levels up from the script
project_root = Path(__file__).parent.parent.parent.parent.parent
load_dotenv(dotenv_path=project_root / ".env")

# Import after path setup
from bot.core.logger import setup_logger  # noqa: E402
from bot.exchange.coindcx_api import CoinDCXAPI  # noqa: E402

# Import core analysis modules (shared logic)
from bot.core.swing_analysis import (  # noqa: E402
    find_swing_points,
    analyze_market_structure,
    apply_bullish_criteria,
    apply_bearish_criteria,
)
from bot.core.redis_keys import get_direction_key  # noqa: E402


class DirectionService:
    """
    Service A: Market Direction Determination

    Analyzes 1-hour candles to determine market structure:
    - bullish: Higher highs and higher lows
    - bearish: Lower highs and lower lows
    - ranged: Mixed structure, no clear trend
    """

    def __init__(self, config_path: str = "../config.yaml"):
        """Initialize the Direction Service."""
        self.config_path = config_path
        self.config = self._load_config()

        # Setup logger
        log_config = self.config.get("logging", {})
        self.logger = setup_logger(
            name="service_a_direction",
            log_level=log_config.get("level", "INFO"),
            log_file="logs/service_a_direction.log",
        )

        # Redis configuration
        redis_config = self.config.get("redis", {})
        self.redis_client = redis.Redis(
            host=redis_config.get("host", "localhost"),
            port=redis_config.get("port", 6379),
            db=redis_config.get("db", 0),
            password=redis_config.get("password"),
            decode_responses=True,
        )

        # Service configuration
        self.key_prefix = redis_config.get("key_prefix", "smc")
        self.direction_ttl = redis_config.get("direction_ttl", 1200)  # 20 minutes
        self.analysis_interval_seconds = redis_config.get(
            "analysis_interval_seconds", 600
        )  # 10 minutes

        # Market configuration
        market_config = self.config.get("market", {})
        self.symbols = market_config.get("symbols", ["BTCUSDT"])
        # Get analysis timeframe from config (used for direction analysis)
        self.timeframe = redis_config.get("analysis_timeframe", "4h")

        # Cascading direction detection - tries multiple configs until direction found
        self.direction_cascade = redis_config.get(
            "direction_detection_cascade",
            [[120, 5], [70, 3], [30, 3]],  # Default: [candles, lookback]
        )
        self.logger.info(f"    Direction cascade: {self.direction_cascade}")

        # Swing Subsequence algorithm parameters for market direction
        self.min_swings_required = redis_config.get(
            "min_swings_required", 3
        )  # Min swing highs AND lows required for direction analysis
        self.subsequence_threshold_pct = redis_config.get(
            "subsequence_threshold_pct", 50.0
        )  # Min % of swings that must form increasing/decreasing subsequence
        self.tiebreaker_delta_threshold_pct = redis_config.get(
            "tiebreaker_delta_threshold_pct", 3.0
        )  # Min % delta for tiebreaker to be conclusive

        # Manipulation candle filter parameters
        self.manipulation_filter_enabled = redis_config.get(
            "manipulation_filter_enabled", True
        )
        self.manipulation_wick_threshold = redis_config.get(
            "manipulation_wick_threshold", 0.65
        )
        self.manipulation_atr_multiplier = redis_config.get(
            "manipulation_atr_multiplier", 3.0
        )

        # API setup (for data fetching)
        api_key = os.getenv("COINDCX_API_KEY")
        api_secret = os.getenv("COINDCX_API_SECRET")

        if not api_key or not api_secret:
            raise ValueError("COINDCX_API_KEY and COINDCX_API_SECRET must be set")

        base_url = self.config.get("exchange", {}).get(
            "base_url", "https://api.coindcx.com"
        )
        self.api = CoinDCXAPI(
            api_key=api_key,
            api_secret=api_secret,
            base_url=base_url,
            logger=self.logger,
            use_futures=True,
            config=self.config,
        )

        self.logger.info("🚀 Direction Service (Service A) initialized")
        self.logger.info(f"   Timeframe: {self.timeframe}")
        self.logger.info(f"   Symbols: {len(self.symbols)}")
        self.logger.info(f"   Redis TTL: {self.direction_ttl}s")
        self.logger.info(
            f"   Analysis interval: {self.analysis_interval_seconds}s ({self.analysis_interval_seconds // 60}min)"
        )

    def _load_config(self) -> dict:
        """Load configuration from YAML file."""
        try:
            with open(self.config_path, "r") as file:
                return yaml.safe_load(file)
        except Exception as e:
            raise ValueError(f"Failed to load config from {self.config_path}: {e}")

    def _get_redis_key(self, symbol: str) -> str:
        """Generate Redis key for direction data."""
        return get_direction_key(symbol, self.key_prefix)

    async def _analyze_market_structure(self, df: pd.DataFrame, symbol: str) -> str:
        """
        Analyze market structure using cascading direction detection.

        Tries multiple configurations (candles, lookback) in sequence until
        a clear direction (bullish/bearish) is found. If all configurations
        return ranged, the final result is ranged.

        Args:
            df: DataFrame with OHLCV data
            symbol: Trading symbol

        Returns:
            "bullish", "bearish", or "ranged"
        """
        try:
            final_direction = "ranged"
            final_filtered_highs = []
            final_filtered_lows = []
            final_df = df

            # Try each cascade configuration
            for idx, cascade_config in enumerate(self.direction_cascade):
                candles_required, lookback = cascade_config
                self.logger.info(
                    f"[{symbol}] CASCADE #{idx + 1}: Trying {candles_required} candles, lookback {lookback}"
                )

                # Check if we have enough data
                if len(df) < candles_required:
                    self.logger.warning(
                        f"[{symbol}] CASCADE #{idx + 1}: Insufficient data: {len(df)} < {candles_required}, skipping"
                    )
                    continue

                # Use only the required candles for this cascade level
                cascade_df = df.tail(candles_required).copy()

                # Find swing points with this lookback
                swing_highs, swing_lows = find_swing_points(
                    cascade_df,
                    lookback=lookback,
                    filter_manipulation=self.manipulation_filter_enabled,
                    manipulation_wick_threshold=self.manipulation_wick_threshold,
                    manipulation_atr_multiplier=self.manipulation_atr_multiplier,
                )

                if len(swing_highs) < 2 or len(swing_lows) < 2:
                    self.logger.info(
                        f"[{symbol}] CASCADE #{idx + 1}: Insufficient swing points (highs={len(swing_highs)}, lows={len(swing_lows)})"
                    )
                    continue

                # Analyze market direction using this configuration
                direction, filtered_highs, filtered_lows, tiebreaker_inconclusive = (
                    self._analyze_market_direction_from_filtered_swings(
                        cascade_df, symbol, lookback
                    )
                )

                self.logger.info(
                    f"[{symbol}] CASCADE #{idx + 1}: Result = {direction.upper()}"
                    + (" (tiebreaker inconclusive)" if tiebreaker_inconclusive else "")
                )

                # If tiebreaker was inconclusive, continue to next cascade
                if tiebreaker_inconclusive:
                    self.logger.info(
                        f"[{symbol}] CASCADE #{idx + 1}: Tiebreaker inconclusive (deltas < {self.tiebreaker_delta_threshold_pct}%), trying next cascade"
                    )
                    continue

                # If we found a clear direction, use it and stop
                if direction in ("bullish", "bearish"):
                    final_direction = direction
                    final_filtered_highs = filtered_highs
                    final_filtered_lows = filtered_lows
                    final_df = cascade_df
                    self.logger.info(
                        f"[{symbol}] ✅ CASCADE SUCCESS: Found {direction.upper()} using config [{candles_required}, {lookback}]"
                    )
                    break
                else:
                    # Keep the ranged result but continue trying
                    if idx == len(self.direction_cascade) - 1:
                        # Last cascade, use this ranged result
                        final_filtered_highs = filtered_highs
                        final_filtered_lows = filtered_lows
                        final_df = cascade_df
                        self.logger.info(
                            f"[{symbol}] ⚠️ CASCADE COMPLETE: All configs returned RANGED, using last config [{candles_required}, {lookback}]"
                        )

            # Publish direction data with filtered swings to Redis
            call_id = f"{symbol}_{int(time.time() * 1000)}"
            self.logger.debug(
                f"[{symbol}] Publishing filtered swings: {len(final_filtered_highs)} highs, {len(final_filtered_lows)} lows (call_id: {call_id})"
            )
            await self._publish_direction_data(
                symbol,
                final_direction,
                final_df,
                final_filtered_highs,
                final_filtered_lows,
                call_id,
            )

            return final_direction

        except Exception as e:
            self.logger.error(f"[{symbol}] Error analyzing market structure: {e}")
            return "ranged"

    def _filter_swings_by_structure(
        self,
        df: pd.DataFrame,
        symbol: str,
        direction: str = "bullish",
        lookback: int = 3,
    ) -> tuple:
        """Filter swings using direction-specific logic (uses core modules)."""
        swing_highs, swing_lows = find_swing_points(
            df,
            lookback=lookback,
            filter_manipulation=self.manipulation_filter_enabled,
            manipulation_wick_threshold=self.manipulation_wick_threshold,
            manipulation_atr_multiplier=self.manipulation_atr_multiplier,
        )

        if direction == "bullish":
            filtered_highs, filtered_lows = apply_bullish_criteria(
                df, swing_highs, swing_lows
            )
        elif direction == "bearish":
            filtered_highs, filtered_lows = apply_bearish_criteria(
                df, swing_highs, swing_lows
            )
        else:
            filtered_highs, filtered_lows = swing_highs, swing_lows

        self.logger.debug(
            f"[{symbol}] Filtered swings ({direction}): "
            f"{len(filtered_highs)} highs, {len(filtered_lows)} lows"
        )
        return filtered_highs, filtered_lows

    def _analyze_market_direction_from_filtered_swings(
        self, df: pd.DataFrame, symbol: str, lookback: int = 3
    ) -> tuple:
        """
        Analyze market direction using Swing Subsequence algorithm.

        Algorithm:
        1. Detect raw swing highs and lows
        2. Find Longest Increasing Subsequence (LIS) and Longest Decreasing Subsequence (LDS)
        3. Calculate threshold based on % of total swings
        4. Determine direction:
           - BULLISH: LIS(highs) >= threshold AND LIS(lows) >= threshold (HH + HL)
           - BEARISH: LDS(highs) >= threshold AND LDS(lows) >= threshold (LH + LL)
           - CONFLICT: Both valid → tiebreaker (must exceed delta threshold)
           - RANGED: Otherwise

        Returns:
            Tuple of (direction, filtered_highs, filtered_lows, tiebreaker_inconclusive)
            tiebreaker_inconclusive: True if tiebreaker was needed but deltas didn't meet threshold
        """
        # Use core module for market structure analysis with Swing Subsequence algorithm
        result = analyze_market_structure(
            df,
            lookback=lookback,
            subsequence_threshold_pct=self.subsequence_threshold_pct,
            min_swings_required=self.min_swings_required,
            tiebreaker_delta_threshold_pct=self.tiebreaker_delta_threshold_pct,
            filter_manipulation=self.manipulation_filter_enabled,
            manipulation_wick_threshold=self.manipulation_wick_threshold,
            manipulation_atr_multiplier=self.manipulation_atr_multiplier,
        )

        swing_highs = result["swing_highs"]
        swing_lows = result["swing_lows"]
        direction = result["direction"]
        reason = result.get("reason", "")

        # Log swing detection
        self.logger.info(
            f"[{symbol}] Swing counts - Total highs: {len(swing_highs)}, Total lows: {len(swing_lows)}"
        )

        # Log Swing Subsequence analysis
        self.logger.info(f"[{symbol}] SWING SUBSEQUENCE ANALYSIS:")
        self.logger.info(
            f"   LIS(highs): {result.get('lis_highs_length', 0)} (threshold: {result.get('highs_threshold', 0)})"
        )
        self.logger.info(
            f"   LDS(highs): {result.get('lds_highs_length', 0)} (threshold: {result.get('highs_threshold', 0)})"
        )
        self.logger.info(
            f"   LIS(lows): {result.get('lis_lows_length', 0)} (threshold: {result.get('lows_threshold', 0)})"
        )
        self.logger.info(
            f"   LDS(lows): {result.get('lds_lows_length', 0)} (threshold: {result.get('lows_threshold', 0)})"
        )
        self.logger.info(f"   Subsequence threshold: {self.subsequence_threshold_pct}%")

        # Log tiebreaker info if used
        if result.get("used_tiebreaker", False):
            tiebreaker_inconclusive = result.get("tiebreaker_inconclusive", False)
            if tiebreaker_inconclusive:
                self.logger.info(
                    f"   🔄 TIEBREAKER INCONCLUSIVE: delta_highs={result.get('delta_highs', 0):+.2f}%, delta_lows={result.get('delta_lows', 0):+.2f}% "
                    f"(threshold: {self.tiebreaker_delta_threshold_pct}%)"
                )
            else:
                self.logger.info(
                    f"   🔄 TIEBREAKER USED: delta_highs={result.get('delta_highs', 0):+.2f}%, delta_lows={result.get('delta_lows', 0):+.2f}%"
                )

        # Log classification and filter swings based on direction
        if direction == "bullish":
            self.logger.info(f"[{symbol}] MARKET CLASSIFICATION: BULLISH ✅ ({reason})")
            # Filter swings using bullish criteria
            filtered_highs, filtered_lows = apply_bullish_criteria(
                df, swing_highs, swing_lows
            )
            self.logger.info(
                f"[{symbol}] Filtered swings (bullish): "
                f"{len(filtered_highs)} HH, {len(filtered_lows)} HL"
            )

        elif direction == "bearish":
            self.logger.info(f"[{symbol}] MARKET CLASSIFICATION: BEARISH ✅ ({reason})")
            # Filter swings using bearish criteria
            filtered_highs, filtered_lows = apply_bearish_criteria(
                df, swing_highs, swing_lows
            )
            self.logger.info(
                f"[{symbol}] Filtered swings (bearish): "
                f"{len(filtered_highs)} LH, {len(filtered_lows)} LL"
            )

        else:  # ranged
            self.logger.info(f"[{symbol}] MARKET CLASSIFICATION: RANGED ⚠️ ({reason})")
            # For ranged markets, use raw swings
            filtered_highs = swing_highs
            filtered_lows = swing_lows

        # Get tiebreaker_inconclusive flag (used to determine if cascade should continue)
        tiebreaker_inconclusive = result.get("tiebreaker_inconclusive", False)

        self.logger.debug(
            f"[{symbol}] Returning direction={direction}, "
            f"highs={len(filtered_highs)}, lows={len(filtered_lows)}, "
            f"tiebreaker_inconclusive={tiebreaker_inconclusive}"
        )
        return direction, filtered_highs, filtered_lows, tiebreaker_inconclusive

    async def _publish_direction_data(
        self,
        symbol: str,
        direction: str,
        df: pd.DataFrame,
        filtered_highs: list,
        filtered_lows: list,
        call_id: str | None = None,
    ) -> None:
        """
        Publish direction data and filtered swings to Redis for Service B to consume.

        Args:
            symbol: Trading symbol
            direction: Market direction ("bullish", "bearish", "ranged")
            df: DataFrame with candle data
            filtered_highs: List of (index, price) tuples for valid swing highs
            filtered_lows: List of (index, price) tuples for valid swing lows
        """
        try:
            # Prepare direction data with filtered swings
            debug_msg = f"[{symbol}] Converting {len(filtered_highs)} highs and {len(filtered_lows)} lows to dict"
            if call_id:
                debug_msg += f" (call_id: {call_id})"
            self.logger.debug(debug_msg)

            # Convert tuples to dicts
            highs_dict = [
                {"index": idx, "price": float(price)} for idx, price in filtered_highs
            ]
            lows_dict = [
                {"index": idx, "price": float(price)} for idx, price in filtered_lows
            ]

            self.logger.debug(f"[{symbol}] Converted highs_dict: {highs_dict}")
            self.logger.debug(f"[{symbol}] Converted lows_dict: {lows_dict}")

            direction_data = {
                "symbol": symbol,
                "direction": direction,
                "timestamp": datetime.now().isoformat(),
                "timeframe": self.timeframe,
                "candles_analyzed": len(df),
                "filtered_highs": highs_dict,
                "filtered_lows": lows_dict,
                "last_candle": {
                    "timestamp": str(df.index[-1]),
                    "open": float(df.iloc[-1]["open"]),
                    "high": float(df.iloc[-1]["high"]),
                    "low": float(df.iloc[-1]["low"]),
                    "close": float(df.iloc[-1]["close"]),
                    "volume": float(df.iloc[-1]["volume"]),
                },
            }

            self.logger.info(
                f"[{symbol}] Direction data preparing is: {direction_data}"
            )

            debug_msg = f"[{symbol}] Direction data prepared: highs={len(direction_data['filtered_highs'])}, lows={len(direction_data['filtered_lows'])}"
            if call_id:
                debug_msg += f" (call_id: {call_id})"
            self.logger.debug(debug_msg)

            # Double-check before storing
            self.logger.debug(
                f"[{symbol}] Final check - direction_data highs: {len(direction_data['filtered_highs'])}, lows: {len(direction_data['filtered_lows'])}"
            )
            if direction_data["filtered_highs"]:
                self.logger.debug(
                    f"[{symbol}] Sample final high: {direction_data['filtered_highs'][0]}"
                )

            # Publish to Redis - only if we have better swing data than existing
            redis_key = self._get_redis_key(symbol)
            new_highs = len(direction_data["filtered_highs"])
            new_lows = len(direction_data["filtered_lows"])

            # Always update with latest direction data - no comparison logic
            should_update = True
            self.logger.debug(f"[{symbol}] Updating Redis with latest direction data")

            if should_update:
                json_data = json.dumps(direction_data)
                self.logger.debug(
                    f"[{symbol}] Storing JSON data: filtered_highs={new_highs}, json_length={len(json_data)}, call_id={call_id} and new lows={new_lows}"
                )
                await self.redis_client.setex(redis_key, self.direction_ttl, json_data)
            else:
                self.logger.debug(
                    f"[{symbol}] Skipping Redis update - existing data is better"
                )

            self.logger.info(
                f"📤 [{symbol}] Published direction: {direction.upper()} (TTL: {self.direction_ttl}s)"
            )

        except Exception as e:
            self.logger.error(f"[{symbol}] Error publishing direction data: {e}")

    async def _analyze_symbol(self, symbol: str) -> tuple[str, str]:
        """
        Analyze market structure for a single symbol.

        Args:
            symbol: Trading symbol to analyze

        Returns:
            Tuple of (symbol, direction) where direction is bullish/bearish/ranged/error
        """
        self.logger.debug(f"[{symbol}] Analysis task started")
        try:
            # Use the maximum candles from cascade configuration
            max_candles = (
                max(cfg[0] for cfg in self.direction_cascade)
                if self.direction_cascade
                else 120
            )
            min_candles = (
                min(cfg[0] for cfg in self.direction_cascade)
                if self.direction_cascade
                else 30
            )

            self.logger.debug(
                f"[{symbol}] Fetching {self.timeframe} candle data (max: {max_candles})"
            )

            # Fetch candle data (max from cascade to allow all levels to work)
            df = await self.api.get_klines(
                pair=symbol,
                interval=self.timeframe,
                limit=max_candles,
            )

            if df is None or len(df) < min_candles:
                self.logger.warning(
                    f"[{symbol}] No/insufficient candle data received (got {len(df) if df is not None else 0}, need at least {min_candles})"
                )
                return symbol, "error"

            # Analyze market structure (this already publishes to Redis)
            direction = await self._analyze_market_structure(df, symbol)
            return symbol, direction

        except Exception as e:
            self.logger.error(f"[{symbol}] Error in symbol analysis: {e}")
            return symbol, "error"

    async def run_analysis_cycle(self) -> None:
        """Run one complete analysis cycle for all symbols."""
        cycle_id = int(time.time())
        self.logger.info(
            f"🔄 Starting direction analysis cycle {cycle_id} for {len(self.symbols)} symbols"
        )

        start_time = time.time()

        # Track results by direction
        direction_results: dict[str, list[str]] = {
            "bullish": [],
            "bearish": [],
            "ranged": [],
            "error": [],
        }

        # Analyze symbols in batches to avoid concurrency issues
        batch_size = 20
        exceptions = []

        for i in range(0, len(self.symbols), batch_size):
            batch = self.symbols[i : i + batch_size]
            self.logger.debug(
                f"Processing batch {i // batch_size + 1}: {len(batch)} symbols"
            )

            tasks = [self._analyze_symbol(symbol) for symbol in batch]
            results = await asyncio.gather(*tasks, return_exceptions=True)

            # Process results
            for result in results:
                if isinstance(result, Exception):
                    exceptions.append(result)
                elif isinstance(result, tuple) and len(result) == 2:
                    symbol, direction = result
                    if direction in direction_results:
                        direction_results[direction].append(symbol)
                    else:
                        direction_results["error"].append(symbol)

            batch_exceptions = [r for r in results if isinstance(r, Exception)]
            if batch_exceptions:
                self.logger.warning(
                    f"⚠️  {len(batch_exceptions)} exceptions in batch {i // batch_size + 1}"
                )

        if exceptions:
            self.logger.warning(
                f"⚠️  {len(exceptions)} total exceptions during analysis cycle"
            )

        cycle_time = time.time() - start_time

        # Print summary
        self._print_cycle_summary(cycle_id, cycle_time, direction_results)

    def _print_cycle_summary(
        self,
        cycle_id: int,
        cycle_time: float,
        direction_results: dict[str, list[str]],
    ) -> None:
        """Print a formatted summary of the analysis cycle results."""
        bullish = direction_results.get("bullish", [])
        bearish = direction_results.get("bearish", [])
        ranged = direction_results.get("ranged", [])
        errors = direction_results.get("error", [])

        total = len(bullish) + len(bearish) + len(ranged) + len(errors)

        self.logger.info("")
        self.logger.info("=" * 70)
        self.logger.info(
            f"📊 CYCLE {cycle_id} SUMMARY - Completed in {cycle_time:.2f}s"
        )
        self.logger.info("=" * 70)
        self.logger.info("")
        self.logger.info(f"   Total Symbols Analyzed: {total}")
        self.logger.info("")

        # Bullish
        self.logger.info(f"   🟢 BULLISH:  {len(bullish):3d} symbols")
        if bullish:
            # Sort and display in rows of 5
            bullish_sorted = sorted(bullish)
            for i in range(0, len(bullish_sorted), 5):
                chunk = bullish_sorted[i : i + 5]
                self.logger.info(f"      {', '.join(chunk)}")

        self.logger.info("")

        # Bearish
        self.logger.info(f"   🔴 BEARISH:  {len(bearish):3d} symbols")
        if bearish:
            bearish_sorted = sorted(bearish)
            for i in range(0, len(bearish_sorted), 5):
                chunk = bearish_sorted[i : i + 5]
                self.logger.info(f"      {', '.join(chunk)}")

        self.logger.info("")

        # Ranged
        self.logger.info(f"   🟡 RANGED:   {len(ranged):3d} symbols")
        if ranged:
            ranged_sorted = sorted(ranged)
            for i in range(0, len(ranged_sorted), 5):
                chunk = ranged_sorted[i : i + 5]
                self.logger.info(f"      {', '.join(chunk)}")

        self.logger.info("")

        # Errors
        if errors:
            self.logger.info(f"   ❌ ERRORS:   {len(errors):3d} symbols")
            errors_sorted = sorted(errors)
            for i in range(0, len(errors_sorted), 5):
                chunk = errors_sorted[i : i + 5]
                self.logger.info(f"      {', '.join(chunk)}")
            self.logger.info("")

        self.logger.info("=" * 70)
        self.logger.info("")

    async def run_service(self, interval_seconds: Optional[int] = None) -> None:
        """
        Run the direction service continuously.

        Args:
            interval_seconds: Seconds between analysis cycles (uses config if None)
        """
        # Use configured interval if none provided
        if interval_seconds is None:
            interval_seconds = self.analysis_interval_seconds

        # Ensure interval_seconds is a valid integer
        try:
            interval_seconds = (
                int(interval_seconds) if interval_seconds is not None else 600
            )
        except (ValueError, TypeError):
            interval_seconds = 600
            self.logger.warning(
                "⚠️  Invalid interval value, using fallback: 600 seconds (10 minutes)"
            )

        self.logger.info(
            "🎯 Starting Direction Service (Service A) - Market Structure Analysis"
        )
        self.logger.info(
            f"   Analysis interval: {interval_seconds} seconds ({interval_seconds // 60} minutes)"
        )
        self.logger.info("=" * 80)

        while True:
            try:
                await self.run_analysis_cycle()
                await asyncio.sleep(interval_seconds)

            except KeyboardInterrupt:
                self.logger.info("🛑 Direction Service stopped by user")
                break
            except Exception as e:
                self.logger.error(f"❌ Direction Service error: {e}")
                await asyncio.sleep(10)  # Brief pause before retry


async def main():
    """Main entry point for Service A."""
    try:
        service = DirectionService()
        await service.run_service()  # Use configured interval
    except Exception as e:
        print(f"Failed to start Direction Service: {e}")
        sys.exit(1)


if __name__ == "__main__":
    # Setup asyncio and run the service
    asyncio.run(main())

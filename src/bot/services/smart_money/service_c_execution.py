import asyncio
import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional
import pandas as pd
import redis.asyncio as redis

from bot.exchange.coindcx_api import CoinDCXAPI


class ExecutionService:
    """
    Service C: Execution Service - Smart Money Concept

    Monitors symbols within POI zones from Service B and executes trades
    when reversal patterns form within 5-minute candles.

    Key Features:
    - Monitors symbols with active POI zones from Service B
    - Uses 5-minute candles for pattern detection
    - Places market orders with SL and TP when reversal patterns form
    - Runs every 1 minute for high-frequency execution
    """

    def __init__(self, config_path: str = "config.yaml"):
        self.config_path = config_path
        self.config = self._load_config()
        self.logger = self._setup_logger()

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
        self.execution_ttl = 3600  # 1 hour TTL for execution data

        # Service configuration
        self.analysis_interval_seconds = 60  # Run every 1 minute

        # Market configuration
        market_config = self.config.get("market", {})
        self.symbols = market_config.get("symbols", [])
        self.timeframe = "5m"  # 5-minute candles for execution
        self.candles_required = 10  # Last 10 candles for pattern analysis

        # Pattern detection parameters
        self.wick_ratio_threshold = 0.3  # Wick must be >30% of candle range
        self.respect_tolerance = 0.005  # 0.5% tolerance for wick respect
        self.close_above_threshold = 0.0015  # 0.15% above previous high
        self.pattern_tolerance = 0.002  # 0.2% tolerance for pattern formation

        # Risk management
        risk_config = self.config.get("risk_management", {})
        self.tp_multiplier = risk_config.get("tp_multiplier", 1.5)  # TP at Xx SL distance (configurable)
        self.sl_multiplier = 1.0  # SL at candle low/high

        # API setup
        self._setup_api()

        self.logger.info("🚀 Execution Service (Service C) initialized")
        self.logger.info(f"   Timeframe: {self.timeframe}")
        self.logger.info(f"   Configured symbols: {len(self.symbols)}")
        self.logger.info(f"   Redis TTL: {self.execution_ttl}s")
        self.logger.info(f"   Analysis interval: {self.analysis_interval_seconds}s")
        self.logger.info("   Active symbols will be determined dynamically from Service B zones")

    def _setup_logger(self) -> logging.Logger:
        """Setup logging for the execution service."""
        logger = logging.getLogger("service_c_execution")
        logger.setLevel(logging.DEBUG)

        # Create formatter
        formatter = logging.Formatter(
            "%(asctime)s - %(name)s - %(levelname)s - %(message)s"
        )

        # Console handler
        console_handler = logging.StreamHandler()
        console_handler.setFormatter(formatter)
        logger.addHandler(console_handler)

        # File handler
        log_dir = Path("logs")
        log_dir.mkdir(exist_ok=True)
        file_handler = logging.FileHandler(log_dir / "service_c_execution.log")
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)

        return logger

    def _load_config(self) -> dict:
        """Load configuration from YAML file."""
        try:
            import yaml
            with open(self.config_path, 'r') as file:
                return yaml.safe_load(file)
        except Exception as e:
            raise ValueError(f"Failed to load config from {self.config_path}: {e}")

    def _setup_api(self) -> None:
        """Setup CoinDCX API with credentials from environment."""
        import os
        from dotenv import load_dotenv

        load_dotenv()  # Load environment variables

        api_key = os.getenv("COINDCX_API_KEY")
        api_secret = os.getenv("COINDCX_API_SECRET")

        if not api_key or not api_secret:
            raise ValueError("COINDCX_API_KEY and COINDCX_API_SECRET must be set")

        # Debug: Log API key status (without revealing the actual keys)
        self.logger.debug(f"API Key loaded: {'Yes' if api_key else 'No'} ({len(api_key) if api_key else 0} chars)")
        self.logger.debug(f"API Secret loaded: {'Yes' if api_secret else 'No'} ({len(api_secret) if api_secret else 0} chars)")

        base_url = self.config.get("exchange", {}).get("base_url", "https://api.coindcx.com")
        self.api = CoinDCXAPI(
            api_key=api_key,
            api_secret=api_secret,
            base_url=base_url,
            logger=self.logger,
            use_futures=True,
            config=self.config,
        )

    def _get_redis_key(self, symbol: str) -> str:
        """Generate Redis key for execution data."""
        return f"{self.key_prefix}:execution:{symbol}"

    def _get_liquidation_key(self, symbol: str) -> str:
        """Generate Redis key for liquidation zone data."""
        return f"{self.key_prefix}:liquidation:{symbol}"

    async def _get_active_symbols(self) -> List[str]:
        """
        Get symbols that have POI zones from Service B (regardless of current price).

        Returns:
            List of symbols with liquidation zones
        """
        try:
            # Get all liquidation keys
            pattern = f"{self.key_prefix}:liquidation:*"
            keys = await self.redis_client.keys(pattern)

            active_symbols = []
            for key in keys:
                # Extract symbol from key
                symbol = key.replace(f"{self.key_prefix}:liquidation:", "")

                # Check if data exists and is valid
                data = await self.redis_client.get(key)
                if data:
                    try:
                        zone_data = json.loads(data)
                        # Check if zones data exists (now a list instead of single zone)
                        liquidation_zones = zone_data.get("liquidation_zones", [])

                        if liquidation_zones and len(liquidation_zones) > 0:  # Valid zones exist
                            active_symbols.append(symbol)
                            self.logger.debug(f"[{symbol}] {len(liquidation_zones)} POI zones available")
                    except json.JSONDecodeError:
                        self.logger.warning(f"[{symbol}] Invalid liquidation data in Redis")

            self.logger.info(f"📊 Found {len(active_symbols)} symbols with POI zones")
            return active_symbols

        except Exception as e:
            self.logger.error(f"Error getting active symbols: {e}")
            return []

    def _detect_reversal_pattern(self, df: pd.DataFrame, direction: str) -> Optional[Dict]:
        """
        Detect 2-candle reversal pattern in 5-minute candles at POI zones.

        Looks back at the last 5 candles (excluding the latest) to find reversal patterns.
        Checks for pattern formation in any of the 2-candle combinations within the lookback period.

        POI zones are areas where price is expected to REVERSE.
        When price enters POI zone, we look for 2-candle reversal patterns that signal
        the start of our intended direction (from Service A).

        Bullish Reversal (LONG entry):
        - Market direction: BULLISH (from Service A)
        - POI zone entered, expect price to reverse UP
        - Pattern: Bearish rejection candle (A) → Bullish confirmation candle (B)

        Bearish Reversal (SHORT entry):
        - Market direction: BEARISH (from Service A)
        - POI zone entered, expect price to reverse DOWN
        - Pattern: Bullish rejection candle (A) → Bearish confirmation candle (B)

        Args:
            df: DataFrame with 5-minute candle data (minimum 8 candles required)
            direction: "bullish" or "bearish" from Service A

        Returns:
            Dict with pattern details or None
        """
        if len(df) < 2:
            return None

        try:
            # Need at least 8 candles to look back 7 candles (last 7 + 1 buffer)
            if len(df) < 8:
                return None

            # Look back at last 7 candles, check for pattern formation (skip latest candle)
            # Check positions: df.iloc[-8:-1] gives us candles at positions -8, -7, -6, -5, -4, -3, -2
            lookback_candles = df.iloc[-8:-1]  # Last 7 candles excluding the absolute latest

            # Check for pattern in sliding windows of 2 candles within these 5
            for i in range(len(lookback_candles) - 1):
                candle_a = lookback_candles.iloc[i]      # Potential rejection candle
                candle_b = lookback_candles.iloc[i + 1]  # Potential confirmation candle

                # Debug: Log which candles we're checking
                self.logger.debug(f"Checking pattern at position {i}: A:{candle_a.name} B:{candle_b.name}")

                pattern_found = self._check_reversal_pattern(candle_a, candle_b, direction, df)
                if pattern_found:
                    return pattern_found

            # No pattern found in the lookback period
            return None

        except Exception as e:
            self.logger.debug(f"Error detecting reversal pattern in lookback: {e}")
            return None

    def _check_reversal_pattern(self, candle_a, candle_b, direction, df):
        """Check if two specific candles form a valid reversal pattern"""

        if direction == "bullish":
            # BULLISH REVERSAL: Bearish rejection → Bullish confirmation (2-candle pattern)

            # Step 1: Candle A should be bearish with significant lower wick (bearish rejection)
            if candle_a['close'] >= candle_a['open']:
                return None  # Candle A not bearish

            candle_a_range = candle_a['high'] - candle_a['low']
            if candle_a_range == 0:
                return None

            # Lower wick should be significant (>30% of range)
            candle_a_lower_wick = min(candle_a['open'], candle_a['close']) - candle_a['low']
            lower_wick_ratio = candle_a_lower_wick / candle_a_range

            if lower_wick_ratio < 0.3:  # Not enough lower wick
                return None

            # Step 2: Candle B should respect 50% of the lower wick
            wick_50_level = candle_a['low'] + (candle_a_lower_wick * 0.5)
            if candle_b['low'] < wick_50_level * 0.995:  # Didn't respect wick (with tolerance)
                return None

            # Step 3: Candle B should be strong bullish candle that closes above Candle A's high
            if candle_b['close'] <= candle_b['open']:
                return None  # Candle B not bullish

            # Calculate 0.15% above Candle A's high for confirmation
            confirmation_level = candle_a['high'] * 1.0015
            if candle_b['close'] <= confirmation_level:
                return None  # Didn't close high enough above Candle A's high

            # Check for failed auction - no candle after Candle A should invalidate the pattern
            candle_a_idx = df.index.get_loc(candle_a.name)
            failed_auction = False

            # For bullish reversal (long trade): ensure no lower lows after Candle A
            for check_idx in range(candle_a_idx + 1, len(df)):
                check_candle = df.iloc[check_idx]
                if check_candle['low'] < candle_a['low']:
                    failed_auction = True
                    break

            if failed_auction:
                return None  # Failed auction - lower low formed after rejection

            # Pattern detected - LONG entry (bullish reversal confirmed)
            # Calculate risk distance from pattern, will apply to live price later
            pattern_entry = candle_b['close']
            pattern_sl = candle_a['low']  # SL at rejection low

            result = {
                "direction": "long",
                "pattern_sl_price": pattern_sl,  # SL level from Candle A
                "pattern_candle": {
                    "timestamp": str(candle_b.name),
                    "open": float(candle_b['open']),
                    "high": float(candle_b['high']),
                    "low": float(candle_b['low']),
                    "close": float(candle_b['close']),
                    "volume": float(candle_b['volume'])
                }
            }
            self.logger.debug(f"Created bullish pattern result: direction={result['direction']}")
            return result

        elif direction == "bearish":
            # BEARISH REVERSAL: Bullish rejection → Bearish confirmation (2-candle pattern)

            # Step 1: Candle A should be bullish with significant upper wick (bullish rejection)
            if candle_a['close'] <= candle_a['open']:
                return None  # Candle A not bullish

            candle_a_range = candle_a['high'] - candle_a['low']
            if candle_a_range == 0:
                return None

            # Upper wick should be significant (>30% of range)
            candle_a_upper_wick = candle_a['high'] - max(candle_a['open'], candle_a['close'])
            upper_wick_ratio = candle_a_upper_wick / candle_a_range

            if upper_wick_ratio < 0.3:  # Not enough upper wick
                return None

            # Step 2: Candle B should respect 50% of the upper wick
            wick_50_level = candle_a['high'] - (candle_a_upper_wick * 0.5)
            if candle_b['high'] > wick_50_level * 1.005:  # Didn't respect wick (with tolerance)
                return None

            # Step 3: Candle B should be strong bearish candle that closes below Candle A's low
            if candle_b['close'] >= candle_b['open']:
                return None  # Candle B not bearish

            # Calculate 0.15% below Candle A's low for confirmation
            confirmation_level = candle_a['low'] * 0.9985
            if candle_b['close'] >= confirmation_level:
                return None  # Didn't close low enough below Candle A's low

            # Check for failed auction - no candle after Candle A should invalidate the pattern
            candle_a_idx = df.index.get_loc(candle_a.name)
            failed_auction = False

            # For bearish reversal (short trade): ensure no higher highs after Candle A
            for check_idx in range(candle_a_idx + 1, len(df)):
                check_candle = df.iloc[check_idx]
                if check_candle['high'] > candle_a['high']:
                    failed_auction = True
                    break

            if failed_auction:
                return None  # Failed auction - higher high formed after rejection

            # Pattern detected - SHORT entry (bearish reversal confirmed)
            # Calculate risk distance from pattern, will apply to live price later
            pattern_entry = candle_b['close']
            pattern_sl = candle_a['high']  # SL at rejection high

            result = {
                "direction": "short",
                "pattern_sl_price": pattern_sl,  # SL level from Candle A
                "pattern_candle": {
                    "timestamp": str(candle_b.name),
                    "open": float(candle_b['open']),
                    "high": float(candle_b['high']),
                    "low": float(candle_b['low']),
                    "close": float(candle_b['close']),
                    "volume": float(candle_b['volume'])
                }
            }
            self.logger.debug(f"Created bearish pattern result: direction={result['direction']}")
            return result

        return None

    def _detect_reversal_pattern_in_zone(self, df: pd.DataFrame, direction: str, poi_low: float, poi_high: float) -> Optional[Dict]:
        self.logger.debug(f"Pattern detection called with direction: {direction}")
        """
        Detect 2-candle reversal pattern within a specific POI zone.

        Args:
            df: DataFrame with 5-minute candle data
            direction: "bullish" or "bearish" from Service A
            poi_low: Lower boundary of POI zone
            poi_high: Upper boundary of POI zone

        Returns:
            Dict with pattern details or None
        """
        if len(df) < 8:
            return None

        try:
            # Look back at last 7 candles, check for pattern formation (skip latest candle)
            lookback_candles = df.iloc[-8:-1]  # Last 7 candles excluding the absolute latest

            # Check for pattern in sliding windows within the lookback period
            for i in range(len(lookback_candles) - 1):
                candle_a = lookback_candles.iloc[i]
                candle_b = lookback_candles.iloc[i + 1]

                # Check if pattern formed within the POI zone
                # At least one of the candles should be within the zone
                candle_a_in_zone = poi_low <= candle_a['low'] <= poi_high or poi_low <= candle_a['high'] <= poi_high
                candle_b_in_zone = poi_low <= candle_b['low'] <= poi_high or poi_low <= candle_b['high'] <= poi_high

                if candle_a_in_zone or candle_b_in_zone:
                    # Check if this forms a valid reversal pattern
                    pattern_result = self._check_reversal_pattern(candle_a, candle_b, direction, df)
                    if pattern_result:
                        return pattern_result

            # No pattern found in lookback period
            return None

        except Exception as e:
            self.logger.debug(f"Error detecting reversal pattern in zone: {e}")
            return None


    async def _execute_trade(self, symbol: str, trade_data: Dict, poi_low: float, poi_high: float) -> bool:
        """
        Execute market order with SL and TP.

        Args:
            symbol: Trading symbol
            trade_data: Trade details from pattern detection

        Returns:
            True if order executed successfully
        """
        try:
            direction = trade_data.get("direction")
            if direction is None:
                self.logger.error(f"❌ [{symbol}] Invalid trade data - direction is None")
                self.logger.error(f"   Trade data: {trade_data}")
                return False
            pattern_sl_price = trade_data["pattern_sl_price"]

            # Get live current price for entry
            try:
                ticker_data = await self.api.get_ticker(symbol)
                entry_price = float(ticker_data.get("last_price", 0)) if ticker_data else 0
                if entry_price <= 0:
                    self.logger.error(f"❌ [{symbol}] Invalid live price: {entry_price}")
                    return False
            except Exception as e:
                self.logger.error(f"❌ [{symbol}] Failed to get live price: {e}")
                return False

            # Calculate SL and TP using pattern SL level (from Candle A) and live entry price
            if direction == "long":
                # Long trade: SL at Candle A low (bearish rejection level)
                sl_price = pattern_sl_price

                # Validate that SL is below entry price
                if sl_price >= entry_price:
                    self.logger.warning(f"⚠️ [{symbol}] Invalid LONG setup - Pattern SL (${sl_price:.6f}) >= Entry (${entry_price:.6f})")
                    self.logger.warning(f"   Pattern SL from Candle A low: {pattern_sl_price:.6f}")
                    return False

                sl_distance = entry_price - sl_price  # Distance from entry to SL
                tp_price = entry_price + (sl_distance * self.tp_multiplier)  # TP at multiplier distance above
            else:  # short
                # Short trade: SL at Candle A high (bullish rejection level)
                sl_price = pattern_sl_price

                # Validate that SL is above entry price
                if sl_price <= entry_price:
                    self.logger.warning(f"⚠️ [{symbol}] Invalid SHORT setup - Pattern SL (${sl_price:.6f}) <= Entry (${entry_price:.6f})")
                    self.logger.warning(f"   Pattern SL from Candle A high: {pattern_sl_price:.6f}")
                    return False

                sl_distance = sl_price - entry_price  # Distance from entry to SL
                tp_price = entry_price - (sl_distance * self.tp_multiplier)  # TP at multiplier distance below

            # Check if symbol already has an open position
            try:
                open_positions = await self.api.get_open_positions()

                active_pos=[item['pair'].replace("B-", "").replace("_", "") for item in open_positions if item['active_pos'] !=0.0]

                self.logger.info(f"[{symbol}] Active positions: {active_pos}")

                if symbol in active_pos:
                    self.logger.info(f"[{symbol}] Symbol already has an open position")
                    return False

            except Exception as e:
                self.logger.warning(f"⚠️ [{symbol}] Could not check for active positions: {e}")
                self.logger.warning("   Proceeding with order placement (position check failed)")

            # No POI zone validation needed - reversal pattern already validated within zone

            self.logger.info(f"📈 [{symbol}] Executing {direction.upper()} trade")
            self.logger.info(f"   Live Entry Price: ${entry_price:.6f} (from API)")
            self.logger.info(f"   SL: ${sl_price:.6f} (Candle A {'low' if direction == 'long' else 'high'}: ${pattern_sl_price:.6f})")
            self.logger.info(f"   SL Distance: {sl_distance:.6f} (entry to pattern SL)")
            self.logger.info(f"   TP: ${tp_price:.6f} ({sl_distance * self.tp_multiplier:.6f} reward)")
            risk_reward = abs(tp_price - entry_price) / sl_distance
            self.logger.info(f"   Risk-Reward: {risk_reward:.2f}:1")

            # 💰 Service C: Position Sizing & Execution
            trade_value_usdt = 10.0  # Fixed $10 trade size as per config
            quantity = trade_value_usdt / entry_price  # Quantity needed for $10 value

            self.logger.info(f"💰 [{symbol}] POSITION SIZING - SERVICE C:")
            self.logger.info(f"   Trade Value: ${trade_value_usdt:.2f} USDT")
            self.logger.info(f"   Entry Price: ${entry_price:.6f}")
            self.logger.info(f"   Calculated Quantity: {quantity:.6f} units")
            self.logger.info(f"   Expected Position Value: ${(quantity * entry_price):.2f} USDT")

            # Ensure minimum quantity to avoid rounding to zero
            if quantity < 0.001:
                self.logger.warning(f"[{symbol}] Quantity {quantity:.6f} too small, using minimum 0.001")
                quantity = 0.001

            # 🚀 Service C: Order Execution
            self.logger.info(f"🚀 [{symbol}] ORDER EXECUTION - SERVICE C:")
            self.logger.info(f"   Exchange: CoinDCX Futures")
            self.logger.info(f"   Symbol: {symbol}")
            self.logger.info(f"   Side: {'BUY' if direction == 'long' else 'SELL'}")
            self.logger.info(f"   Order Type: MARKET")
            self.logger.info(f"   Quantity: {quantity:.6f} units")
            self.logger.info(f"   Stop Loss: {sl_price:.6f}")
            self.logger.info(f"   Take Profit: {tp_price:.6f}")

            # Get current market price for execution context
            current_market_price = None
            try:
                ticker_data = await self.api.get_ticker(symbol)
                if ticker_data and "last_price" in ticker_data:
                    current_market_price = ticker_data["last_price"]
                    self.logger.info(f"   Current Market Price: {current_market_price:.6f}")
                    self.logger.info(f"   Slippage Check: {abs(current_market_price - entry_price)/entry_price*100:.2f}% from signal")
                else:
                    self.logger.warning(f"   Current Price: Unavailable")
            except Exception as e:
                self.logger.warning(f"   Current Price: Error retrieving ({e})")

            # Place market order
            self.logger.info(f"📡 [{symbol}] SENDING ORDER TO API...")
            order_result = await self.api.place_order(
                pair=symbol,
                price=current_market_price,  # MARKET orders don't need price parameter
                side="buy" if direction == "long" else "sell",
                order_type="MARKET",
                quantity=quantity,
                stop_loss=sl_price,
                take_profit=tp_price
            )

            if order_result:
                self.logger.info(f"✅ [{symbol}] Order executed successfully")

                # Store trade data in Redis
                execution_data = {
                    "symbol": symbol,
                    "direction": direction,
                    "entry_price": entry_price,
                    "sl_price": sl_price,
                    "tp_price": tp_price,
                    "quantity": quantity,
                    "timestamp": datetime.now().isoformat(),
                    "pattern_candle": trade_data["pattern_candle"],
                    "order_result": order_result
                }

                redis_key = self._get_redis_key(symbol)
                await self.redis_client.setex(
                    redis_key,
                    self.execution_ttl,
                    json.dumps(execution_data)
                )

                return True
            else:
                self.logger.error(f"❌ [{symbol}] Order execution failed")
                return False

        except Exception as e:
            self.logger.error(f"[{symbol}] Error executing trade: {e}")
            return False

    async def _analyze_symbol(self, symbol: str) -> None:
        """
        Analyze a single symbol for execution patterns.

        Args:
            symbol: Trading symbol to analyze
        """
        try:
            # Get direction from Service A via liquidation zone data
            liquidation_key = self._get_liquidation_key(symbol)
            zone_data = await self.redis_client.get(liquidation_key)

            if not zone_data:
                self.logger.debug(f"[{symbol}] No liquidation zone data found for key: {liquidation_key}")
                return

            self.logger.debug(f"[{symbol}] Retrieved zone data: {zone_data[:200]}...")

            try:
                zone_info = json.loads(zone_data)
                self.logger.debug(f"[{symbol}] Zone data keys: {list(zone_info.keys())}")

                # Extract direction data from Service A (stored in zone data by Service B)
                direction_data = zone_info.get("direction", {})
                if isinstance(direction_data, dict):
                    direction = direction_data.get("direction")
                else:
                    direction = direction_data

                self.logger.debug(f"[{symbol}] Direction from zone data: {direction}")

                if not direction or direction == "ranged":
                    self.logger.debug(f"[{symbol}] No clear direction ({direction})")
                    return

                # Extract liquidation zones
                liquidation_zones = zone_info.get("liquidation_zones", [])
                self.logger.debug(f"[{symbol}] Loaded {len(liquidation_zones)} zones from Service B")

                if not liquidation_zones:
                    self.logger.debug(f"[{symbol}] No liquidation zones found")
                    return

                if not direction or direction == "ranged":
                    self.logger.debug(f"[{symbol}] No clear direction ({direction})")
                    return

                # 🔍 Service A: Direction Analysis Details (from zone data)
                service_a_direction = direction
                candles_analyzed = direction_data.get("candles_analyzed", 0) if isinstance(direction_data, dict) else 0
                last_candle = direction_data.get("last_candle", {}) if isinstance(direction_data, dict) else {}
                zone_count = len(liquidation_zones)

                self.logger.info(f"🔍 [{symbol}] DIRECTION FROM SERVICE A (via Service B):")
                self.logger.info(f"   Market Direction: {service_a_direction.upper()}")
                self.logger.info(f"   Analysis Window: {candles_analyzed} candles")
                self.logger.info(f"   POI Zones Available: {zone_count}")
                if last_candle and isinstance(last_candle, dict):
                    self.logger.info(f"   Last Candle: O:{last_candle.get('open', 0):.6f} H:{last_candle.get('high', 0):.6f} L:{last_candle.get('low', 0):.6f} C:{last_candle.get('close', 0):.6f}")
                self.logger.info(f"   Bias: {'BULLISH' if service_a_direction == 'bullish' else 'BEARISH' if service_a_direction == 'bearish' else 'NEUTRAL'}")

                if not liquidation_zones:
                    self.logger.debug(f"[{symbol}] No liquidation zones found")
                    return

                self.logger.info(f"📍 [{symbol}] POI ZONES FROM SERVICE B: {len(liquidation_zones)} zones")

                for i, zone in enumerate(liquidation_zones):
                    poi_low = zone.get("low", 0)
                    poi_high = zone.get("high", 0)
                    zone_type = zone.get("type", "unknown")
                    confidence = zone.get("confidence", 0)
                    zone_size_percent = ((poi_high - poi_low) / poi_low * 100) if poi_low > 0 else 0

                    self.logger.info(f"   Zone #{i+1}: {zone_type.upper()} [{poi_low:.6f}, {poi_high:.6f}] ({zone_size_percent:.2f}%)")

                # Get live current price from API
                try:
                    ticker_data = await self.api.get_ticker(symbol)
                    current_price = float(ticker_data.get("last_price", 0)) if ticker_data else 0
                except Exception as e:
                    self.logger.warning(f"[{symbol}] Failed to get live price: {e}, using cached price")
                    # Use last price from first zone as fallback
                    current_price = liquidation_zones[0].get("last_price", 0) if liquidation_zones else 0

                self.logger.info(f"   Current Price: {current_price:.6f}")

            except json.JSONDecodeError:
                self.logger.warning(f"[{symbol}] Invalid zone data format")
                return

            # Fetch 5-minute candle data
            df = await self.api.get_klines(
                pair=symbol,
                interval=self.timeframe,
                limit=self.candles_required
            )

            if df is None or len(df) < self.candles_required:
                self.logger.debug(f"[{symbol}] Insufficient 5m candle data")
                return

            # Check ALL POI zones for reversal patterns
            trade_executed = False

            for i, zone in enumerate(liquidation_zones):
                poi_low = zone.get("low", 0)
                poi_high = zone.get("high", 0)
                zone_type = zone.get("type", "unknown")

                # Validate zone data
                if poi_low <= 0 or poi_high <= 0 or poi_high <= poi_low:
                    self.logger.debug(f"[{symbol}] Skipping invalid zone #{i+1}: [{poi_low:.6f}, {poi_high:.6f}]")
                    continue

                self.logger.debug(f"[{symbol}] Checking Zone #{i+1} [{poi_low:.6f}, {poi_high:.6f}] for patterns")

                # Detect reversal pattern within this specific zone
                pattern = self._detect_reversal_pattern_in_zone(df, direction, poi_low, poi_high)

                if pattern and pattern.get("direction") is not None:
                    # Add zone information to pattern
                    pattern['zone_index'] = i
                    pattern['poi_low'] = poi_low
                    pattern['poi_high'] = poi_high
                    pattern['zone_type'] = zone_type

                    # 🎯 Service C: Pattern Detection Analysis
                    direction = pattern["direction"]
                    pattern_sl_price = pattern["pattern_sl_price"]
                    candle = pattern['pattern_candle']

                    self.logger.info(f"🎯 [{symbol}] REVERSAL PATTERN DETECTED - SERVICE C:")
                    self.logger.info(f"   Zone #{i+1}: {zone_type.upper()} [{poi_low:.6f}, {poi_high:.6f}]")
                    self.logger.info(f"   Signal Type: {direction.upper()} reversal at POI zone")
                    self.logger.info(f"   Pattern Candle: O:{candle['open']:.6f} H:{candle['high']:.6f} L:{candle['low']:.6f} C:{candle['close']:.6f}")
                    self.logger.info(f"   Reversal: Price reversed from {'bullish' if direction == 'bearish' else 'bearish'} to {direction}")
                    self.logger.info(f"   Pattern SL Level: ${pattern_sl_price:.6f} (from Candle A)")

                    # Execute trade
                    success = await self._execute_trade(symbol, pattern, poi_low, poi_high)

                    if success:
                        self.logger.info(f"✅ [{symbol}] TRADE EXECUTION COMPLETE:")
                        self.logger.info(f"   Status: Order placed successfully")
                        self.logger.info(f"   Next: Monitor for fill confirmation")
                        trade_executed = True
                        break  # Only execute one trade per symbol per cycle
                    else:
                        self.logger.warning(f"⚠️ [{symbol}] TRADE EXECUTION SKIPPED:")
                        self.logger.warning(f"   Status: Trade not executed")
                        self.logger.warning(f"   Reason: Active position already exists or validation failed")

            if not trade_executed:
                self.logger.debug(f"[{symbol}] No reversal pattern detected in any zone - conditions not met")

        except Exception as e:
            self.logger.error(f"[{symbol}] Error in execution analysis: {e}")

    async def run_analysis_cycle(self) -> None:
        """Run one complete analysis cycle for all active symbols."""
        self.logger.info("🔄 Starting execution analysis cycle")

        start_time = asyncio.get_event_loop().time()

        try:
            # Get symbols with active POI zones
            active_symbols = await self._get_active_symbols()

            # Log total symbols with zone data available
            total_symbols_with_zones = len(active_symbols)
            self.logger.info(f"🎯 Execution cycle: {total_symbols_with_zones} symbols have zone data available")

            if not active_symbols:
                self.logger.info("ℹ️ No symbols with active POI zones")
                return

            # Analyze each active symbol concurrently
            tasks = [self._analyze_symbol(symbol) for symbol in active_symbols]
            await asyncio.gather(*tasks, return_exceptions=True)

        except Exception as e:
            self.logger.error(f"Error in execution cycle: {e}")

        cycle_time = asyncio.get_event_loop().time() - start_time
        self.logger.info(f"✅ Execution cycle completed in {cycle_time:.2f} seconds")

    async def run_service(self, interval_seconds: Optional[int] = None) -> None:
        """
        Run the execution service continuously.

        Args:
            interval_seconds: Override default analysis interval
        """
        if interval_seconds:
            self.analysis_interval_seconds = interval_seconds

        self.logger.info("🎯 Starting Execution Service (Service C) - Pattern Execution")
        self.logger.info(f"   Analysis interval: {self.analysis_interval_seconds} seconds")
        self.logger.info("=" * 80)

        while True:
            try:
                await self.run_analysis_cycle()

                # Wait for next cycle
                await asyncio.sleep(self.analysis_interval_seconds)

            except Exception as e:
                self.logger.error(f"Error in execution service loop: {e}")
                await asyncio.sleep(60)  # Wait before retrying


async def main():
    """Main entry point for the execution service."""
    import argparse

    parser = argparse.ArgumentParser(description="Smart Money Concept - Execution Service")
    parser.add_argument("--config", default="config.yaml", help="Path to config file")
    parser.add_argument("--interval", type=int, default=60, help="Analysis interval in seconds")

    args = parser.parse_args()

    service = ExecutionService(config_path=args.config)
    await service.run_service(interval_seconds=args.interval)


if __name__ == "__main__":
    asyncio.run(main())
"""
Price cache manager for storing real-time price data from websockets.
Reduces network usage by replacing REST API calls with cached websocket data.
Uses Redis for persistent storage instead of CSV files.
"""

import time
import asyncio
from datetime import datetime
from typing import Dict, Optional, Tuple, List, Any
import logging
import json

try:
    from redis.asyncio import Redis  # type: ignore

    redis_available = True
except ImportError:
    Redis = None  # type: ignore
    redis_available = False


class PriceCache:
    """
    Thread-safe cache for storing real-time price data from websockets.
    Uses Redis for persistent storage.
    """

    def __init__(
        self,
        cache_timeout: float = 30.0,
        redis_host: str = "localhost",
        redis_port: int = 6379,
        redis_db: int = 0,
        redis_password: Optional[str] = None,
        logger: Optional[logging.Logger] = None,
    ):
        """
        Initialize price cache with Redis backend.

        Args:
            cache_timeout: How long to keep price data before considering it stale (seconds)
            redis_host: Redis server hostname
            redis_port: Redis server port
            redis_db: Redis database number
            redis_password: Redis password (optional)
            logger: Optional logger instance
        """
        if not redis_available or Redis is None:
            raise ImportError(
                "redis package is required. Install with: pip install redis"
            )

        self.cache_timeout = cache_timeout
        self.logger = logger or logging.getLogger(__name__)

        # Redis connection
        self.redis_client = Redis(
            host=redis_host,
            port=redis_port,
            db=redis_db,
            password=redis_password,
            decode_responses=True,
        )

        # Async lock for Redis operations (serialize optional critical sections)
        self._lock = asyncio.Lock()

        # Redis keys
        self._redis_keys = {
            "prices": "price_cache:prices",
            "order_books": "price_cache:order_books",
            "trades": "price_cache:trades",
        }

        self.logger.info(
            f"PriceCache initialized with {cache_timeout}s timeout and Redis backend"
        )

    async def update_price(self, symbol: str, price: float) -> None:
        """
        Update price for a symbol and persist to Redis.

        Args:
            symbol: Trading symbol (e.g., "BTCUSDT")
            price: Current price
        """

        # self.logger.debug(f"Updating price for {symbol}: {price}")
        timestamp = time.time()
        # Persist price updates to Redis asynchronously
        asyncio.create_task(self._persist_price_to_redis(symbol, price, timestamp))

    async def update_order_book(
        self, symbol: str, order_book: Dict[str, List[List[float]]]
    ) -> None:
        """
        Update order book data for a symbol and persist to Redis.

        Args:
            symbol: Trading symbol (e.g., "BTCUSDT")
            order_book: Order book data {'bids': [[price, size], ...], 'asks': [[price, size], ...]}
        """
        timestamp = time.time()
        # Persist order book updates to Redis asynchronously
        asyncio.create_task(
            self._persist_order_book_to_redis(symbol, order_book, timestamp)
        )

        # Commented out to reduce log noise - order book updates happen frequently
        # if self.logger.isEnabledFor(logging.DEBUG):
        #     self.logger.debug(
        #         f"📊 Updated order book for {symbol}: "
        #         f"{len(order_book.get('bids', []))} bids, "
        #         f"{len(order_book.get('asks', []))} asks"
        #     )

    async def _persist_price_to_redis(
        self, symbol: str, price: float, timestamp: float
    ) -> None:
        """
        Persist price update to Redis with TTL (60 seconds for scalping).

        Args:
            symbol: Trading symbol
            price: Current price
            timestamp: Unix timestamp
        """
        try:
            # Prepare price data for Redis
            price_data = {
                "price": price,
                "timestamp": timestamp,
                "formatted_time": datetime.fromtimestamp(timestamp).strftime(
                    "%Y-%m-%d %H:%M:%S"
                ),
            }

            # Store in Redis hash with TTL (60 seconds for scalping)
            await self.redis_client.hset(  # type: ignore
                self._redis_keys["prices"], symbol, json.dumps(price_data)
            )

            # Set TTL on the hash key (60 seconds for scalping)
            await self.redis_client.expire(self._redis_keys["prices"], 60)  # type: ignore

            # if self.logger.isEnabledFor(logging.DEBUG):
            #     self.logger.debug(f"Persisted price update for {symbol} to Redis")

        except Exception as e:
            self.logger.error(f"Error persisting price to Redis for {symbol}: {e}")

    async def _persist_order_book_to_redis(
        self, symbol: str, order_book: Dict[str, List[List[float]]], timestamp: float
    ) -> None:
        """
        Persist order book update to Redis with TTL (60 seconds for scalping).

        Args:
            symbol: Trading symbol
            order_book: Order book data {'bids': [[price, size], ...], 'asks': [[price, size], ...]}
            timestamp: Unix timestamp
        """
        try:
            # Prepare order book data for Redis
            order_book_data = {
                "order_book": order_book,
                "timestamp": timestamp,
                "formatted_time": datetime.fromtimestamp(timestamp).strftime(
                    "%Y-%m-%d %H:%M:%S"
                ),
                "bid_count": len(order_book.get("bids", [])),
                "ask_count": len(order_book.get("asks", [])),
            }

            # Store in Redis hash with TTL (60 seconds for scalping)
            await self.redis_client.hset(  # type: ignore
                self._redis_keys["order_books"], symbol, json.dumps(order_book_data)
            )

            # Set TTL on the hash key (60 seconds for scalping)
            await self.redis_client.expire(self._redis_keys["order_books"], 60)  # type: ignore

            # if self.logger.isEnabledFor(logging.DEBUG):
            #     self.logger.debug(
            #         f"📊 Persisted order book update for {symbol} to Redis: "
            #         f"{order_book_data['bid_count']} bids, {order_book_data['ask_count']} asks"
            #     )

        except Exception as e:
            self.logger.error(f"Error persisting order book to Redis for {symbol}: {e}")

    async def _get_price_from_redis(self, symbol: str) -> Optional[Tuple[float, float]]:
        """Fetch price from Redis and return (price, timestamp)."""
        try:
            raw = await self.redis_client.hget(self._redis_keys["prices"], symbol)  # type: ignore
            if not raw:
                return None
            data = json.loads(raw)
            price = data.get("price")
            timestamp = data.get("timestamp")
            if price is None or timestamp is None:
                return None
            # Stale check
            if time.time() - float(timestamp) > self.cache_timeout:
                return None
            return float(price), float(timestamp)
        except Exception as e:
            self.logger.error(f"Error fetching price from Redis for {symbol}: {e}")
            return None

    async def get_price(self, symbol: str) -> Optional[float]:
        """
        Get current price for a symbol. Falls back to Redis if local cache is stale/missing.
        """
        redis_price = await self._get_price_from_redis(symbol)
        if redis_price:
            price, _ = redis_price
            return price
        return None

    async def get_price_with_timestamp(
        self, symbol: str
    ) -> Optional[Tuple[float, float]]:
        """Get price and timestamp directly from Redis."""
        redis_price = await self._get_price_from_redis(symbol)
        if redis_price:
            price, timestamp = redis_price
            return price, timestamp
        return None

    async def has_fresh_price(self, symbol: str) -> bool:
        """Check if fresh price is available (memory or Redis)."""
        price = await self.get_price(symbol)
        return price is not None

    async def get_all_prices(self) -> Dict[str, float]:
        """Get all fresh prices from Redis (filters by cache_timeout)."""
        try:
            data = await self.redis_client.hgetall(self._redis_keys["prices"])  # type: ignore
            current_time = time.time()
            fresh_prices: Dict[str, float] = {}
            for symbol, raw in data.items():
                try:
                    parsed = json.loads(raw)
                    price = parsed.get("price")
                    timestamp = parsed.get("timestamp")
                    if price is None or timestamp is None:
                        continue
                    if current_time - float(timestamp) <= self.cache_timeout:
                        fresh_prices[symbol] = float(price)
                except Exception:
                    continue
            return fresh_prices
        except Exception as e:
            self.logger.error(f"Error getting all prices from Redis: {e}")
            return {}

    async def clear(self) -> None:
        """Clear price data from Redis."""
        try:
            await self.redis_client.delete(self._redis_keys["prices"])  # type: ignore
            self.logger.info("Cleared price cache entries in Redis")
        except Exception as e:
            self.logger.error(f"Error clearing price cache in Redis: {e}")

    async def get_cache_stats(self) -> Dict:
        """Get cache statistics from Redis."""
        try:
            total_entries = await self.redis_client.hlen(self._redis_keys["prices"])  # type: ignore
            return {
                "total_entries": total_entries,
                "cache_timeout": self.cache_timeout,
            }
        except Exception as e:
            self.logger.error(f"Error getting price cache stats from Redis: {e}")
            return {
                "total_entries": 0,
                "cache_timeout": self.cache_timeout,
            }

    async def _get_order_book_from_redis(
        self, symbol: str
    ) -> Optional[Tuple[Dict[str, List[List[float]]], float]]:
        """Fetch order book from Redis and return (book, timestamp)."""
        try:
            raw = await self.redis_client.hget(self._redis_keys["order_books"], symbol)  # type: ignore
            if not raw:
                return None
            data = json.loads(raw)
            order_book = data.get("order_book")
            timestamp = data.get("timestamp")
            if not order_book or timestamp is None:
                return None
            if time.time() - float(timestamp) > self.cache_timeout:
                return None
            return order_book, float(timestamp)
        except Exception as e:
            self.logger.error(f"Error fetching order book from Redis for {symbol}: {e}")
            return None

    async def get_order_book(
        self, symbol: str
    ) -> Optional[Dict[str, List[List[float]]]]:
        """Get cached order book directly from Redis."""
        redis_book = await self._get_order_book_from_redis(symbol)
        if redis_book:
            order_book, _ = redis_book
            self.logger.debug(f"[{symbol}] Order book fetched from Redis: {order_book}")
            return order_book
        return None

    async def get_order_book_stats(
        self,
    ) -> Dict[str, Any]:  # pyright: ignore[reportGeneralTypeIssues]
        """Get statistics about cached order book data from Redis."""
        try:
            total_symbols = await self.redis_client.hlen(
                self._redis_keys["order_books"]
            )  # type: ignore
            return {
                "total_symbols": total_symbols,
            }
        except Exception as e:
            self.logger.error(f"Error getting order book stats from Redis: {e}")
            return {"total_symbols": 0}

    async def update_trade(self, symbol: str, trade_data: Dict[str, Any]) -> None:
        """
        Update trade data for a symbol.

        Args:
            symbol: Trading symbol (e.g., "BTCUSDT")
            trade_data: Trade data {'timestamp': int, 'price': float, 'quantity': float, 'is_buy': bool}
        """
        # Commented out to reduce log noise - trade updates happen frequently
        # self.logger.debug(f"📈 Trade update for {symbol}: {trade_data}")

        # Persist trade data to Redis asynchronously
        asyncio.create_task(self._persist_trade_to_redis(symbol, trade_data))

    async def _persist_trade_to_redis(
        self, symbol: str, trade_data: Dict[str, Any]
    ) -> None:
        """
        Persist trade data to Redis list (maintains chronological order) with TTL (60 seconds for scalping).

        Args:
            symbol: Trading symbol
            trade_data: Trade data {'timestamp': int, 'price': float, 'quantity': float, 'symbol': str}
        """
        try:
            # Format trade data for Redis
            timestamp_seconds = (
                trade_data["timestamp"] / 1000
                if trade_data["timestamp"] > 1e10
                else trade_data["timestamp"]
            )

            formatted_trade = {
                "timestamp": trade_data["timestamp"],
                "price": trade_data["price"],
                "quantity": trade_data["quantity"],
                "symbol": symbol,
                "formatted_time": datetime.fromtimestamp(timestamp_seconds).strftime(
                    "%Y-%m-%d %H:%M:%S"
                ),
            }

            # Add to Redis list (left push to maintain chronological order)
            trade_key = f"{self._redis_keys['trades']}:{symbol}"
            await self.redis_client.lpush(trade_key, json.dumps(formatted_trade))  # type: ignore

            # Trim list to keep only last 1000 trades per symbol
            await self.redis_client.ltrim(trade_key, 0, 999)  # type: ignore

            # Set TTL on the list key (60 seconds for scalping)
            await self.redis_client.expire(trade_key, 60)  # type: ignore

            # Commented out to reduce log noise - trade updates happen very frequently
            # if self.logger.isEnabledFor(logging.DEBUG):
            #     self.logger.debug(f"Persisted trade for {symbol} to Redis")

        except Exception as e:
            self.logger.error(f"Error persisting trade to Redis for {symbol}: {e}")

    async def get_recent_trades(
        self, symbol: str, limit: int = 50
    ) -> List[Dict[str, Any]]:
        """
        Get recent trades for a symbol from Redis.

        Args:
            symbol: Trading symbol
            limit: Maximum number of recent trades to return

        Returns:
            List of recent trade data
        """
        return await self.get_recent_trades_from_redis(symbol, limit=limit)

    async def get_recent_trades_from_redis(
        self, symbol: str, limit: int = 50
    ) -> List[Dict[str, Any]]:
        """
        Get recent trades for a symbol from Redis.

        Args:
            symbol: Trading symbol
            limit: Maximum number of recent trades to return

        Returns:
            List of recent trade data from Redis
        """
        try:
            trade_key = f"{self._redis_keys['trades']}:{symbol}"
            # Get trades from Redis list (most recent first due to LPUSH)
            raw_trades = await self.redis_client.lrange(trade_key, 0, limit - 1)  # type: ignore

            trades = []
            for raw_trade in raw_trades:
                try:
                    trade_data = json.loads(raw_trade)
                    trades.append(trade_data)
                except json.JSONDecodeError:
                    continue

            return trades[::-1]  # Reverse to get chronological order (oldest first)

        except Exception as e:
            self.logger.error(f"Error retrieving trades from Redis for {symbol}: {e}")
            return []

    async def load_cached_data_from_redis(self) -> None:
        """
        No-op: Redis is the source of truth; nothing to preload into memory.
        """
        self.logger.info("load_cached_data_from_redis: no-op (Redis-only mode)")

    async def clear_redis_cache(self) -> None:
        """
        Clear all cached data from Redis.
        """
        try:
            # Get all keys related to price cache
            keys_to_delete = [
                self._redis_keys["prices"],
                self._redis_keys["order_books"],
            ]

            # Add trade keys
            trade_keys = await self.redis_client.keys(f"{self._redis_keys['trades']}:*")
            keys_to_delete.extend(trade_keys)

            if keys_to_delete:
                await self.redis_client.delete(*keys_to_delete)  # type: ignore

            self.logger.info(f"Cleared {len(keys_to_delete)} Redis cache keys")

        except Exception as e:
            self.logger.error(f"Error clearing Redis cache: {e}")

    async def get_redis_stats(self) -> Dict[str, Any]:
        """
        Get Redis cache statistics.

        Returns:
            Dictionary with Redis cache statistics
        """
        try:
            stats = {}

            # Price data stats
            price_count = await self.redis_client.hlen(self._redis_keys["prices"])  # type: ignore
            stats["redis_prices"] = price_count

            # Order book stats
            order_book_count = await self.redis_client.hlen(
                self._redis_keys["order_books"]
            )  # type: ignore
            stats["redis_order_books"] = order_book_count

            # Trade stats
            trade_keys = await self.redis_client.keys(f"{self._redis_keys['trades']}:*")  # type: ignore
            stats["redis_trade_symbols"] = len(trade_keys)

            # Total trade count
            total_trades = 0
            for key in trade_keys:
                trade_count = await self.redis_client.llen(key)  # type: ignore
                total_trades += trade_count
            stats["redis_total_trades"] = total_trades

            return stats

        except Exception as e:
            self.logger.error(f"Error getting Redis stats: {e}")
            return {}

    async def verify_order_book_in_redis(self, symbol: str) -> Optional[Dict[str, Any]]:
        """
        Verify if order book data exists in Redis for a symbol.

        Args:
            symbol: Trading symbol to check

        Returns:
            Order book data from Redis if available, None otherwise
        """
        try:
            raw_data = await self.redis_client.hget(
                self._redis_keys["order_books"], symbol
            )  # type: ignore

            if not raw_data:
                return None

            data = json.loads(raw_data)
            age_seconds = time.time() - data["timestamp"]

            return {
                "symbol": symbol,
                "exists": True,
                "age_seconds": age_seconds,
                "fresh": age_seconds <= self.cache_timeout,
                "bid_count": data.get("bid_count", 0),
                "ask_count": data.get("ask_count", 0),
                "timestamp": data.get("timestamp"),
                "formatted_time": data.get("formatted_time"),
            }

        except Exception as e:
            self.logger.error(f"Error verifying order book in Redis for {symbol}: {e}")
            return None


# Global price cache instance
_price_cache_instance: Optional[PriceCache] = None
_price_cache_timeout: float = 30.0  # Default timeout
_price_cache_redis_config: Dict[str, Any] = {
    "redis_host": "localhost",
    "redis_port": 6379,
    "redis_db": 0,
    "redis_password": None,
}


def get_price_cache(
    cache_timeout: Optional[float] = None, **redis_config
) -> PriceCache:
    """
    Get the global price cache instance with Redis support.

    Args:
        cache_timeout: Optional cache timeout in seconds
        **redis_config: Redis configuration (redis_host, redis_port, redis_db, redis_password)

    Returns:
        PriceCache instance
    """
    global _price_cache_instance, _price_cache_timeout, _price_cache_redis_config

    # Update Redis config if provided
    if redis_config:
        _price_cache_redis_config.update(redis_config)

    # If timeout is provided and different from current, recreate cache
    if cache_timeout is not None and cache_timeout != _price_cache_timeout:
        _price_cache_timeout = cache_timeout
        _price_cache_instance = PriceCache(
            cache_timeout=cache_timeout, **_price_cache_redis_config
        )
    elif _price_cache_instance is None:
        _price_cache_instance = PriceCache(
            cache_timeout=_price_cache_timeout, **_price_cache_redis_config
        )

    return _price_cache_instance


def set_price_cache(cache: PriceCache) -> None:
    """Set the global price cache instance."""
    global _price_cache_instance
    _price_cache_instance = cache


async def initialize_price_cache_from_redis(
    cache_timeout: Optional[float] = None, **redis_config
) -> PriceCache:
    """
    Initialize price cache and load data from Redis.

    Args:
        cache_timeout: Optional cache timeout in seconds
        **redis_config: Redis configuration

    Returns:
        Initialized PriceCache instance with data loaded from Redis
    """
    cache = get_price_cache(cache_timeout=cache_timeout, **redis_config)

    # Load cached data from Redis
    await cache.load_cached_data_from_redis()

    return cache

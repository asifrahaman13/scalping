"""
Redis Storage - Repository Layer

Provides Redis client abstraction for all Smart Money Concept services.
Handles connection, key management, and data operations.

Used by:
- Service A (Direction Analysis)
- Service B (Liquidation Zone Analysis)
- Service C (Execution)
"""

import json
import logging
from typing import Any, Dict, List, Optional

import redis.asyncio as redis


class RedisRepository:
    """
    Redis repository for Smart Money Concept data.

    Encapsulates all Redis operations with typed methods for each data type.
    """

    def __init__(
        self,
        host: str = "localhost",
        port: int = 6379,
        db: int = 0,
        password: Optional[str] = None,
        key_prefix: str = "smc",
        logger: Optional[logging.Logger] = None,
    ):
        """
        Initialize Redis repository.

        Args:
            host: Redis host
            port: Redis port
            db: Redis database number
            password: Optional Redis password
            key_prefix: Prefix for all keys (default: "smc")
            logger: Optional logger instance
        """
        self.host = host
        self.port = port
        self.db = db
        self.password = password
        self.key_prefix = key_prefix
        self.logger = logger or logging.getLogger("redis_repository")

        self._client: Optional[redis.Redis] = None

    # =========================================================================
    # Connection Management
    # =========================================================================

    def connect(self) -> redis.Redis:
        """
        Create and return Redis client.

        Returns:
            Redis client instance
        """
        if self._client is None:
            self._client = redis.Redis(
                host=self.host,
                port=self.port,
                db=self.db,
                password=self.password,
                decode_responses=True,
            )
            self.logger.info(
                f"✅ Redis connected: {self.host}:{self.port}, db={self.db}"
            )
        return self._client

    @property
    def client(self) -> redis.Redis:
        """Get the Redis client, connecting if necessary."""
        if self._client is None:
            return self.connect()
        return self._client

    async def close(self) -> None:
        """Close Redis connection."""
        if self._client:
            await self._client.close()
            self._client = None
            self.logger.info("🔌 Redis connection closed")

    async def ping(self) -> bool:
        """Test Redis connection."""
        try:
            await self.client.ping()
            return True
        except Exception as e:
            self.logger.error(f"❌ Redis ping failed: {e}")
            return False

    # =========================================================================
    # Key Generation (internal)
    # =========================================================================

    def _direction_key(self, symbol: str) -> str:
        """Generate key for direction data."""
        return f"{self.key_prefix}:direction:{symbol}"

    def _liquidation_key(self, symbol: str) -> str:
        """Generate key for liquidation zone data."""
        return f"{self.key_prefix}:liquidation:{symbol}"

    def _execution_key(self, symbol: str) -> str:
        """Generate key for execution data."""
        return f"{self.key_prefix}:execution:{symbol}"

    # =========================================================================
    # Direction Data Operations (Service A)
    # =========================================================================

    async def get_direction(self, symbol: str) -> Optional[Dict[str, Any]]:
        """
        Get direction data for a symbol.

        Args:
            symbol: Trading symbol

        Returns:
            Direction data dict or None if not found
        """
        try:
            key = self._direction_key(symbol)
            data = await self.client.get(key)
            if data:
                return json.loads(data)
            return None
        except Exception as e:
            self.logger.error(f"❌ Failed to get direction for {symbol}: {e}")
            return None

    async def set_direction(
        self, symbol: str, data: Dict[str, Any], ttl: int
    ) -> bool:
        """
        Store direction data for a symbol.

        Args:
            symbol: Trading symbol
            data: Direction data to store
            ttl: Time-to-live in seconds

        Returns:
            True if successful
        """
        try:
            key = self._direction_key(symbol)
            await self.client.setex(key, ttl, json.dumps(data))
            return True
        except Exception as e:
            self.logger.error(f"❌ Failed to set direction for {symbol}: {e}")
            return False

    async def get_all_directions(self) -> List[Dict[str, Any]]:
        """
        Get all direction data.

        Returns:
            List of direction data dicts
        """
        try:
            pattern = f"{self.key_prefix}:direction:*"
            keys = await self.client.keys(pattern)
            results = []

            for key in keys:
                data = await self.client.get(key)
                if data:
                    parsed = json.loads(data)
                    results.append(parsed)

            return results
        except Exception as e:
            self.logger.error(f"❌ Failed to get all directions: {e}")
            return []

    # =========================================================================
    # Liquidation Zone Operations (Service B)
    # =========================================================================

    async def get_liquidation(self, symbol: str) -> Optional[Dict[str, Any]]:
        """
        Get liquidation zone data for a symbol.

        Args:
            symbol: Trading symbol

        Returns:
            Liquidation data dict or None if not found
        """
        try:
            key = self._liquidation_key(symbol)
            data = await self.client.get(key)
            if data:
                return json.loads(data)
            return None
        except Exception as e:
            self.logger.error(f"❌ Failed to get liquidation for {symbol}: {e}")
            return None

    async def set_liquidation(
        self, symbol: str, data: Dict[str, Any], ttl: int
    ) -> bool:
        """
        Store liquidation zone data for a symbol.

        Args:
            symbol: Trading symbol
            data: Liquidation data to store
            ttl: Time-to-live in seconds

        Returns:
            True if successful
        """
        try:
            key = self._liquidation_key(symbol)
            await self.client.setex(key, ttl, json.dumps(data))
            return True
        except Exception as e:
            self.logger.error(f"❌ Failed to set liquidation for {symbol}: {e}")
            return False

    async def get_active_liquidation_symbols(self) -> List[str]:
        """
        Get all symbols with active liquidation zones.

        Returns:
            List of symbol names
        """
        try:
            pattern = f"{self.key_prefix}:liquidation:*"
            keys = await self.client.keys(pattern)

            symbols = []
            prefix_len = len(f"{self.key_prefix}:liquidation:")
            for key in keys:
                symbol = key[prefix_len:]
                symbols.append(symbol)

            return symbols
        except Exception as e:
            self.logger.error(f"❌ Failed to get active liquidation symbols: {e}")
            return []

    # =========================================================================
    # Execution Data Operations (Service C)
    # =========================================================================

    async def get_execution(self, symbol: str) -> Optional[Dict[str, Any]]:
        """
        Get execution data for a symbol.

        Args:
            symbol: Trading symbol

        Returns:
            Execution data dict or None if not found
        """
        try:
            key = self._execution_key(symbol)
            data = await self.client.get(key)
            if data:
                return json.loads(data)
            return None
        except Exception as e:
            self.logger.error(f"❌ Failed to get execution for {symbol}: {e}")
            return None

    async def set_execution(
        self, symbol: str, data: Dict[str, Any], ttl: int
    ) -> bool:
        """
        Store execution data for a symbol.

        Args:
            symbol: Trading symbol
            data: Execution data to store
            ttl: Time-to-live in seconds

        Returns:
            True if successful
        """
        try:
            key = self._execution_key(symbol)
            await self.client.setex(key, ttl, json.dumps(data))
            return True
        except Exception as e:
            self.logger.error(f"❌ Failed to set execution for {symbol}: {e}")
            return False

    # =========================================================================
    # Generic Operations
    # =========================================================================

    async def get(self, key: str) -> Optional[str]:
        """Generic get operation."""
        try:
            return await self.client.get(key)
        except Exception as e:
            self.logger.error(f"❌ Failed to get key {key}: {e}")
            return None

    async def setex(self, key: str, ttl: int, value: str) -> bool:
        """Generic setex operation."""
        try:
            await self.client.setex(key, ttl, value)
            return True
        except Exception as e:
            self.logger.error(f"❌ Failed to setex key {key}: {e}")
            return False

    async def keys(self, pattern: str) -> List[str]:
        """Get keys matching pattern."""
        try:
            return await self.client.keys(pattern)
        except Exception as e:
            self.logger.error(f"❌ Failed to get keys for pattern {pattern}: {e}")
            return []


def create_redis_repository(config: Dict[str, Any], logger: Optional[logging.Logger] = None) -> RedisRepository:
    """
    Factory function to create RedisRepository from config dict.

    Args:
        config: Configuration dict with 'redis' section
        logger: Optional logger

    Returns:
        Configured RedisRepository instance
    """
    redis_config = config.get("redis", {})
    return RedisRepository(
        host=redis_config.get("host", "localhost"),
        port=redis_config.get("port", 6379),
        db=redis_config.get("db", 0),
        password=redis_config.get("password"),
        key_prefix=redis_config.get("key_prefix", "smc"),
        logger=logger,
    )

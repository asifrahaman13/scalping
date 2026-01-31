"""
Repository Layer - External Service Integrations

This module provides data access abstractions for external services:
- MongoDB: Trade data persistence
- Redis: Caching and messaging

Used by:
- Service A (Direction Analysis)
- Service B (Liquidation Zone Analysis)
- Service C (Execution)
- Validation Scripts
"""

from bot.repository.mongodb_storage import MongoDBStorage, get_mongodb_storage
from bot.repository.redis_storage import RedisRepository, create_redis_repository

__all__ = [
    # MongoDB
    "MongoDBStorage",
    "get_mongodb_storage",
    # Redis
    "RedisRepository",
    "create_redis_repository",
]

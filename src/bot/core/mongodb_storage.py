"""
MongoDB storage for Fabian signals using Motor (async MongoDB driver).
"""

import logging
from typing import Dict, Any, Optional
from datetime import datetime, timezone
import numpy as np
from motor.motor_asyncio import (
    AsyncIOMotorClient,
    AsyncIOMotorDatabase,
    AsyncIOMotorCollection,
)


def _convert_numpy_types(obj: Any) -> Any:
    """
    Recursively convert numpy types to native Python types for MongoDB storage.

    Args:
        obj: Object that may contain numpy types

    Returns:
        Object with numpy types converted to Python types
    """
    if isinstance(obj, np.ndarray):
        return obj.tolist()
    elif isinstance(obj, np.bool_):
        return bool(obj)
    elif isinstance(obj, np.integer):
        return int(obj)
    elif isinstance(obj, np.floating):
        return float(obj)
    elif isinstance(obj, dict):
        return {
            str(key) if isinstance(key, int) else key: _convert_numpy_types(value)
            for key, value in obj.items()
        }
    elif isinstance(obj, (list, tuple)):
        return [_convert_numpy_types(item) for item in obj]
    else:
        return obj


class MongoDBStorage:
    """Async MongoDB storage for trading signals and data."""

    def __init__(
        self,
        connection_string: str = "mongodb://localhost:27017",
        database_name: str = "scalping_bot",
        logger: Optional[logging.Logger] = None,
    ):
        """
        Initialize MongoDB storage.

        Args:
            connection_string: MongoDB connection string
            database_name: Database name
            logger: Optional logger instance
        """
        self.connection_string = connection_string
        self.database_name = database_name
        self.logger = logger or logging.getLogger(__name__)

        self.client: Optional[AsyncIOMotorClient] = None
        self.database: Optional[AsyncIOMotorDatabase] = None
        self.signals_collection: Optional[AsyncIOMotorCollection] = None

        self.logger.info(
            f"MongoDB storage initialized: {connection_string}/{database_name}"
        )

    async def connect(self) -> None:
        """Connect to MongoDB."""
        try:
            self.client = AsyncIOMotorClient(self.connection_string)
            self.database = self.client[self.database_name]
            self.signals_collection = self.database.signals

            # Test connection
            await self.client.admin.command("ping")
            self.logger.info("✅ Connected to MongoDB successfully")

        except Exception as e:
            self.logger.error(f"❌ Failed to connect to MongoDB: {e}")
            raise

    async def disconnect(self) -> None:
        """Disconnect from MongoDB."""
        if self.client:
            self.client.close()
            self.logger.info("Disconnected from MongoDB")

    async def store_fabian_signal(self, signal_data: Dict[str, Any]) -> bool:
        """
        Store a Fabian signal in MongoDB.

        Args:
            signal_data: Complete signal dictionary

        Returns:
            True if stored successfully, False otherwise
        """
        if self.signals_collection is None:
            self.logger.error("MongoDB not connected")
            return False

        try:
            # Convert numpy types to Python types for MongoDB compatibility
            cleaned_signal_data = _convert_numpy_types(signal_data)

            # Prepare document for storage
            document = {
                "symbol": cleaned_signal_data.get("symbol"),
                "timestamp": cleaned_signal_data.get(
                    "timestamp", datetime.now(timezone.utc)
                ),
                "signal_type": cleaned_signal_data.get("signal_type", "fabian_market"),
                "direction": cleaned_signal_data.get("direction"),
                "entry_price": cleaned_signal_data.get("entry_price"),
                "stop_loss": cleaned_signal_data.get("stop_loss"),
                "take_profit": cleaned_signal_data.get("take_profit"),
                "confidence": cleaned_signal_data.get("confidence", 0.0),
                "reason": cleaned_signal_data.get("reason", ""),
                # Market state data
                "market_state": cleaned_signal_data.get("market_state", {}),
                # Location data
                "location": cleaned_signal_data.get("location", {}),
                # Session info
                "session": cleaned_signal_data.get("session"),
                # Raw signal data (also cleaned)
                "raw_data": cleaned_signal_data,
                # Metadata
                "stored_at": datetime.now(timezone.utc),
                "version": "1.0",
            }

            # Insert document
            result = await self.signals_collection.insert_one(document)

            self.logger.info(
                f"✅ Stored Fabian signal for {signal_data.get('symbol')} "
                f"(ID: {result.inserted_id})"
            )

            return True

        except Exception as e:
            self.logger.error(
                f"❌ Failed to store signal for {signal_data.get('symbol')}: {e}"
            )
            return False

    async def get_signals(
        self,
        symbol: Optional[str] = None,
        direction: Optional[str] = None,
        limit: int = 100,
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
    ) -> list:
        """
        Retrieve stored signals with optional filtering.

        Args:
            symbol: Filter by symbol (optional)
            direction: Filter by direction 'long'/'short' (optional)
            limit: Maximum number of results
            start_date: Filter signals after this date
            end_date: Filter signals before this date

        Returns:
            List of signal documents
        """
        if self.signals_collection is None:
            self.logger.error("MongoDB not connected")
            return []

        try:
            # Build query
            query = {}
            if symbol:
                query["symbol"] = symbol
            if direction:
                query["direction"] = direction
            if start_date or end_date:
                date_query = {}
                if start_date:
                    date_query["$gte"] = start_date
                if end_date:
                    date_query["$lte"] = end_date
                query["timestamp"] = date_query

            # Execute query
            cursor = (
                self.signals_collection.find(query).sort("timestamp", -1).limit(limit)
            )
            signals = await cursor.to_list(length=limit)

            self.logger.debug(f"Retrieved {len(signals)} signals from MongoDB")
            return signals

        except Exception as e:
            self.logger.error(f"❌ Failed to retrieve signals: {e}")
            return []

    async def get_signal_stats(self) -> Dict[str, Any]:
        """
        Get statistics about stored signals.

        Returns:
            Dictionary with signal statistics
        """
        if self.signals_collection is None:
            self.logger.error("MongoDB not connected")
            return {}

        try:
            # Total count
            total_count = await self.signals_collection.count_documents({})

            # Count by direction
            long_count = await self.signals_collection.count_documents(
                {"direction": "long"}
            )
            short_count = await self.signals_collection.count_documents(
                {"direction": "short"}
            )

            # Count by symbol (top 10)
            pipeline = [
                {"$group": {"_id": "$symbol", "count": {"$sum": 1}}},
                {"$sort": {"count": -1}},
                {"$limit": 10},
            ]
            symbol_stats = await self.signals_collection.aggregate(pipeline).to_list(
                length=None
            )

            # Recent signals (last 24 hours)
            yesterday = datetime.now(timezone.utc).replace(
                hour=0, minute=0, second=0, microsecond=0
            )
            recent_count = await self.signals_collection.count_documents(
                {"timestamp": {"$gte": yesterday}}
            )

            stats = {
                "total_signals": total_count,
                "long_signals": long_count,
                "short_signals": short_count,
                "recent_signals_24h": recent_count,
                "top_symbols": symbol_stats,
                "generated_at": datetime.now(timezone.utc),
            }

            self.logger.info(
                f"Signal stats: {total_count} total, {long_count} long, {short_count} short"
            )
            return stats

        except Exception as e:
            self.logger.error(f"❌ Failed to get signal stats: {e}")
            return {}


# Global MongoDB storage instance
_mongodb_storage: Optional[MongoDBStorage] = None


def get_mongodb_storage(
    connection_string: str = "mongodb://localhost:27017",
    database_name: str = "scalping_bot",
) -> MongoDBStorage:
    """
    Get the global MongoDB storage instance.

    Args:
        connection_string: MongoDB connection string
        database_name: Database name

    Returns:
        MongoDBStorage instance
    """
    global _mongodb_storage

    if _mongodb_storage is None:
        _mongodb_storage = MongoDBStorage(
            connection_string=connection_string,
            database_name=database_name,
        )

    return _mongodb_storage


async def initialize_mongodb_storage(
    connection_string: str = "mongodb://localhost:27017",
    database_name: str = "scalping_bot",
) -> MongoDBStorage:
    """
    Initialize and connect to MongoDB storage.

    Args:
        connection_string: MongoDB connection string
        database_name: Database name

    Returns:
        Connected MongoDBStorage instance
    """
    storage = get_mongodb_storage(connection_string, database_name)
    await storage.connect()
    return storage

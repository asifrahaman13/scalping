"""
MongoDB Storage Module for Trade Data Persistence

Handles storing comprehensive trade data including orders, positions,
market structure analysis, and performance metrics.
"""

from datetime import datetime
from typing import Dict, List, Optional, Any
import logging
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo.errors import ConnectionFailure, ServerSelectionTimeoutError


class MongoDBStorage:
    """
    MongoDB storage handler for trading system data.

    Stores comprehensive trade information including:
    - Order executions and details
    - Position management
    - Market structure analysis
    - Performance metrics
    """

    def __init__(
        self,
        host: str = "localhost",
        port: int = 27017,
        database: str = "smart_money_trading",
        username: Optional[str] = None,
        password: Optional[str] = None,
        logger: Optional[logging.Logger] = None,
    ):
        """
        Initialize MongoDB connection.

        Args:
            host: MongoDB host
            port: MongoDB port
            database: Database name
            username: Optional username
            password: Optional password
            logger: Optional logger instance
        """
        self.host = host
        self.port = port
        self.database_name = database
        self.username = username
        self.password = password
        self.logger = logger or logging.getLogger("mongodb_storage")

        self.client: Optional[AsyncIOMotorClient] = None
        self.db = None
        self.connected = False

    async def connect(self) -> bool:
        """
        Establish connection to MongoDB.

        Returns:
            True if connection successful, False otherwise
        """
        try:
            # Build connection string
            if self.username and self.password:
                connection_string = f"mongodb://{self.username}:{self.password}@{self.host}:{self.port}/{self.database_name}"
            else:
                connection_string = (
                    f"mongodb://{self.host}:{self.port}/{self.database_name}"
                )

            # Create async client with timeout settings
            self.client = AsyncIOMotorClient(
                connection_string,
                serverSelectionTimeoutMS=5000,
                connectTimeoutMS=5000,
                socketTimeoutMS=5000,
            )

            # Test connection asynchronously
            await self.client.admin.command("ping")
            self.db = self.client[self.database_name]
            self.connected = True

            self.logger.info(
                f"✅ Connected to MongoDB at {self.host}:{self.port}, database: {self.database_name}"
            )

            # Create indexes for better performance
            await self._create_indexes()

            return True

        except (ConnectionFailure, ServerSelectionTimeoutError) as e:
            self.logger.error(f"❌ Failed to connect to MongoDB: {e}")
            self.connected = False
            return False
        except Exception as e:
            self.logger.error(f"❌ Unexpected error connecting to MongoDB: {e}")
            self.connected = False
            return False

    async def _create_indexes(self):
        """Create database indexes for optimal query performance."""
        if self.db is None:
            self.logger.warning(
                "⚠️ Database connection not available for index creation"
            )
            return

        try:
            # Orders collection indexes
            orders_collection = self.db.orders
            await orders_collection.create_index([("symbol", 1), ("timestamp", -1)])
            await orders_collection.create_index([("order_id", 1)], unique=True)
            await orders_collection.create_index([("status", 1), ("timestamp", -1)])

            # Positions collection indexes
            positions_collection = self.db.positions
            await positions_collection.create_index(
                [("symbol", 1), ("status", 1), ("timestamp", -1)]
            )

            # Market analysis collection indexes
            analysis_collection = self.db.market_analysis
            await analysis_collection.create_index([("symbol", 1), ("timestamp", -1)])
            await analysis_collection.create_index(
                [("direction", 1), ("timestamp", -1)]
            )

            self.logger.info("✅ Database indexes created successfully")

        except Exception as e:
            self.logger.warning(f"⚠️ Failed to create indexes: {e}")

    async def save_order_execution(self, order_data: Dict[str, Any]) -> bool:
        """
        Save comprehensive order execution data to MongoDB.

        Args:
            order_data: Complete order execution information

        Returns:
            True if saved successfully, False otherwise
        """
        if not self.connected or self.db is None:
            self.logger.error("❌ MongoDB not connected")
            return False

        try:
            # Ensure timestamp is in correct format
            if isinstance(order_data.get("timestamp"), str):
                # Convert string timestamp to datetime if needed
                try:
                    order_data["timestamp"] = datetime.fromisoformat(
                        order_data["timestamp"].replace("Z", "+00:00")
                    )
                except (ValueError, TypeError):
                    pass  # Keep as string if conversion fails

            # Add metadata
            order_data["saved_at"] = datetime.utcnow()
            order_data["version"] = "1.0"

            # Insert into orders collection
            result = await self.db.orders.insert_one(order_data)

            if result.acknowledged:
                self.logger.info(
                    f"✅ Order saved to MongoDB: {order_data.get('order_id', 'unknown')}"
                )
                return True
            else:
                self.logger.error("❌ Order save not acknowledged by MongoDB")
                return False

        except Exception as e:
            self.logger.error(f"❌ Failed to save order to MongoDB: {e}")
            return False

    async def save_market_analysis(self, analysis_data: Dict[str, Any]) -> bool:
        """
        Save market structure analysis data.

        Args:
            analysis_data: Market analysis information

        Returns:
            True if saved successfully, False otherwise
        """
        if not self.connected or self.db is None:
            self.logger.error("❌ MongoDB not connected")
            return False

        try:
            # Add timestamp and metadata
            analysis_data["saved_at"] = datetime.utcnow()
            analysis_data["version"] = "1.0"

            # Insert into market_analysis collection
            result = await self.db.market_analysis.insert_one(analysis_data)

            if result.acknowledged:
                self.logger.info(
                    f"✅ Market analysis saved to MongoDB: {analysis_data.get('symbol', 'unknown')}"
                )
                return True
            else:
                self.logger.error("❌ Market analysis save not acknowledged by MongoDB")
                return False

        except Exception as e:
            self.logger.error(f"❌ Failed to save market analysis to MongoDB: {e}")
            return False

    async def get_recent_orders(
        self, symbol: Optional[str] = None, limit: int = 50
    ) -> List[Dict]:
        """
        Retrieve recent orders from database.

        Args:
            symbol: Optional symbol filter
            limit: Maximum number of orders to return

        Returns:
            List of recent orders
        """
        if not self.connected or self.db is None:
            self.logger.error("❌ MongoDB not connected")
            return []

        try:
            query = {}
            if symbol:
                query["symbol"] = symbol

            cursor = self.db.orders.find(query).sort("timestamp", -1).limit(limit)
            orders = await cursor.to_list(length=limit)

            return orders

        except Exception as e:
            self.logger.error(f"❌ Failed to retrieve orders from MongoDB: {e}")
            return []

    async def get_market_analysis_history(
        self, symbol: str, limit: int = 100
    ) -> List[Dict]:
        """
        Retrieve market analysis history for a symbol.

        Args:
            symbol: Trading symbol
            limit: Maximum number of records to return

        Returns:
            List of market analysis records
        """
        if not self.connected or self.db is None:
            self.logger.error("❌ MongoDB not connected")
            return []

        try:
            cursor = (
                self.db.market_analysis.find({"symbol": symbol})
                .sort("timestamp", -1)
                .limit(limit)
            )
            analysis = await cursor.to_list(length=limit)

            return analysis

        except Exception as e:
            self.logger.error(
                f"❌ Failed to retrieve market analysis from MongoDB: {e}"
            )
            return []

    async def close(self):
        """Close MongoDB connection."""
        if self.client:
            self.client.close()
            self.connected = False
            self.logger.info("🔌 MongoDB connection closed")


# Global instance for easy access
_mongodb_instance: Optional[MongoDBStorage] = None


async def get_mongodb_storage(
    host: str = "localhost",
    port: int = 27017,
    database: str = "smart_money_trading",
    username: Optional[str] = None,
    password: Optional[str] = None,
    logger: Optional[logging.Logger] = None,
) -> Optional[MongoDBStorage]:
    """
    Get or create MongoDB storage instance.

    Returns:
        MongoDBStorage instance or None if connection fails
    """
    global _mongodb_instance

    if _mongodb_instance is None:
        _mongodb_instance = MongoDBStorage(
            host=host,
            port=port,
            database=database,
            username=username,
            password=password,
            logger=logger,
        )

        # Attempt connection
        connected = await _mongodb_instance.connect()
        if not connected:
            _mongodb_instance = None
            return None

    return _mongodb_instance

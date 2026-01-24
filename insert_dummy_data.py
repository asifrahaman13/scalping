#!/usr/bin/env python3
"""
Insert dummy trade data into MongoDB for testing purposes.
"""

import asyncio
import sys
from pathlib import Path
from datetime import datetime, timedelta
import random

# Add src to path
sys.path.insert(0, str(Path(__file__).parent / "src"))

from bot.core.mongodb_storage import get_mongodb_storage


async def insert_dummy_trades():
    """Insert 5 dummy trade records into MongoDB."""

    # Initialize MongoDB storage
    mongodb = await get_mongodb_storage()
    if not mongodb:
        print("❌ Failed to connect to MongoDB")
        return

    print("📊 Inserting 5 dummy trade records...")

    # Sample trade data
    dummy_trades = [
        {
            "symbol": "BTCUSDT",
            "direction": "long",
            "order_type": "MARKET",
            "timestamp": (datetime.now() - timedelta(hours=2)).isoformat(),
            "execution_timestamp": (datetime.now() - timedelta(hours=2)).isoformat(),
            "entry_price": 45000.50,
            "quantity": 0.0022,
            "trade_value_usdt": 99.00,
            "stop_loss_price": 44500.00,
            "take_profit_price": 46000.00,
            "sl_distance": 500.50,
            "tp_distance": 1000.00,
            "risk_reward_ratio": 2.0,
            "poi_zone": {
                "low": 44800.00,
                "high": 45200.00,
                "type": "support",
                "confidence": 0.8,
                "size_percent": 0.89,
                "origin_candle": {
                    "timestamp": (datetime.now() - timedelta(hours=5)).isoformat(),
                    "open": 44850.00,
                    "high": 44900.00,
                    "low": 44750.00,
                    "close": 44800.00,
                    "volume": 1250000.0
                },
                "raw_low": 44750.00,
                "raw_high": 44900.00
            },
            # Legacy fields for backward compatibility
            "poi_zone_low": 44800.00,
            "poi_zone_high": 45200.00,
            "poi_zone_size_percent": 0.89,
            "poi_zone_type": "support",
            "market_structure": "bullish",
            "swing_highs": [{"index": 22, "price": 45100}, {"index": 32, "price": 44900}],
            "swing_lows": [{"index": 7, "price": 44700}, {"index": 16, "price": 44850}],
            "candles_analyzed": 70,
            "pattern_candle": {
                "timestamp": (datetime.now() - timedelta(hours=2, minutes=15)).isoformat(),
                "open": 44950.00,
                "high": 45050.00,
                "low": 44880.00,
                "close": 45000.50,
                "volume": 1250000.0
            },
            "pattern_sl_price": 44800.00,
            "pattern_timestamp": (datetime.now() - timedelta(hours=2, minutes=15)).isoformat(),
            "market_price_at_execution": 45000.50,
            "slippage_percent": 0.0,
            "order_id": f"dummy_btc_{random.randint(1000, 9999)}",
            "order_status": "filled",
            "exchange": "CoinDCX Futures",
            "leverage": 1,
            "service": "smart_money_execution",
            "service_version": "C_v1.0",
            "config": {
                "timeframe": "15m",
                "candles_required": 10,
                "pattern_detection_lookback": 3,
                "confirmation_margin_percent": 0.0015,
                "wick_respect_tolerance": 0.0,
                "tp_multiplier": 1.0
            },
            "trend_direction": "bullish",
            "pattern_type": "reversal",
            "zone_touch_type": "A(in_zone) B(in_zone)",
            "unrealized_pnl": 150.50,
            "realized_pnl": 0.0,
            "status": "open",
            "exit_reason": None,
            "created_at": (datetime.now() - timedelta(hours=2)).isoformat(),
            "last_updated": (datetime.now() - timedelta(hours=2)).isoformat(),
        },
        {
            "symbol": "ETHUSDT",
            "direction": "short",
            "order_type": "MARKET",
            "timestamp": (datetime.now() - timedelta(hours=1, minutes=30)).isoformat(),
            "execution_timestamp": (datetime.now() - timedelta(hours=1, minutes=30)).isoformat(),
            "entry_price": 2450.75,
            "quantity": 0.0408,
            "trade_value_usdt": 100.00,
            "stop_loss_price": 2475.00,
            "take_profit_price": 2425.00,
            "sl_distance": 24.25,
            "tp_distance": 25.75,
            "risk_reward_ratio": 1.06,
            "poi_zone": {
                "low": 2470.00,
                "high": 2490.00,
                "type": "resistance",
                "confidence": 0.8,
                "size_percent": 0.81,
                "origin_candle": {
                    "timestamp": (datetime.now() - timedelta(hours=2)).isoformat(),
                    "open": 2480.00,
                    "high": 2490.00,
                    "low": 2470.00,
                    "close": 2475.00,
                    "volume": 850000.0
                },
                "raw_low": 2470.00,
                "raw_high": 2490.00
            },
            "poi_zone_low": 2470.00,
            "poi_zone_high": 2490.00,
            "poi_zone_size_percent": 0.81,
            "poi_zone_type": "resistance",
            "market_structure": "bearish",
            "swing_highs": [{"index": 15, "price": 2480}, {"index": 25, "price": 2475}],
            "swing_lows": [{"index": 10, "price": 2440}, {"index": 20, "price": 2450}],
            "candles_analyzed": 70,
            "pattern_candle": {
                "timestamp": (datetime.now() - timedelta(hours=1, minutes=45)).isoformat(),
                "open": 2460.00,
                "high": 2470.00,
                "low": 2445.00,
                "close": 2450.75,
                "volume": 850000.0
            },
            "pattern_sl_price": 2475.00,
            "pattern_timestamp": (datetime.now() - timedelta(hours=1, minutes=45)).isoformat(),
            "market_price_at_execution": 2450.75,
            "slippage_percent": 0.0,
            "order_id": f"dummy_eth_{random.randint(1000, 9999)}",
            "order_status": "filled",
            "exchange": "CoinDCX Futures",
            "leverage": 1,
            "service": "smart_money_execution",
            "service_version": "C_v1.0",
            "config": {
                "timeframe": "15m",
                "candles_required": 10,
                "pattern_detection_lookback": 3,
                "confirmation_margin_percent": 0.0015,
                "wick_respect_tolerance": 0.0,
                "tp_multiplier": 1.0
            },
            "trend_direction": "bearish",
            "pattern_type": "reversal",
            "zone_touch_type": "A(in_zone) B(in_zone)",
            "unrealized_pnl": -12.50,
            "realized_pnl": 0.0,
            "status": "open",
            "exit_reason": None,
            "created_at": (datetime.now() - timedelta(hours=1, minutes=30)).isoformat(),
            "last_updated": (datetime.now() - timedelta(hours=1, minutes=30)).isoformat(),
        },
        {
            "symbol": "ADAUSDT",
            "direction": "long",
            "order_type": "MARKET",
            "timestamp": (datetime.now() - timedelta(hours=3)).isoformat(),
            "execution_timestamp": (datetime.now() - timedelta(hours=3)).isoformat(),
            "entry_price": 0.3850,
            "quantity": 259.74,
            "trade_value_usdt": 100.00,
            "stop_loss_price": 0.3800,
            "take_profit_price": 0.3950,
            "sl_distance": 0.0050,
            "tp_distance": 0.0100,
            "risk_reward_ratio": 2.0,
            "poi_zone": {
                "low": 0.3820,
                "high": 0.3880,
                "type": "support",
                "confidence": 0.8,
                "size_percent": 1.57,
                "origin_candle": {
                    "timestamp": (datetime.now() - timedelta(hours=4)).isoformat(),
                    "open": 0.3830,
                    "high": 0.3850,
                    "low": 0.3815,
                    "close": 0.3825,
                    "volume": 2500000.0
                },
                "raw_low": 0.3815,
                "raw_high": 0.3850
            },
            "poi_zone_low": 0.3820,
            "poi_zone_high": 0.3880,
            "poi_zone_size_percent": 1.57,
            "poi_zone_type": "support",
            "market_structure": "bullish",
            "swing_highs": [{"index": 18, "price": 0.3870}, {"index": 28, "price": 0.3865}],
            "swing_lows": [{"index": 12, "price": 0.3810}, {"index": 22, "price": 0.3825}],
            "candles_analyzed": 70,
            "pattern_candle": {
                "timestamp": (datetime.now() - timedelta(hours=3, minutes=15)).isoformat(),
                "open": 0.3825,
                "high": 0.3860,
                "low": 0.3815,
                "close": 0.3850,
                "volume": 2500000.0
            },
            "pattern_sl_price": 0.3810,
            "pattern_timestamp": (datetime.now() - timedelta(hours=3, minutes=15)).isoformat(),
            "market_price_at_execution": 0.3850,
            "slippage_percent": 0.0,
            "order_id": f"dummy_ada_{random.randint(1000, 9999)}",
            "order_status": "filled",
            "exchange": "CoinDCX Futures",
            "leverage": 1,
            "service": "smart_money_execution",
            "service_version": "C_v1.0",
            "config": {
                "timeframe": "15m",
                "candles_required": 10,
                "pattern_detection_lookback": 3,
                "confirmation_margin_percent": 0.0015,
                "wick_respect_tolerance": 0.0,
                "tp_multiplier": 1.0
            },
            "trend_direction": "bullish",
            "pattern_type": "reversal",
            "zone_touch_type": "A(in_zone) B(in_zone)",
            "unrealized_pnl": 2.60,
            "realized_pnl": 0.0,
            "status": "open",
            "exit_reason": None,
            "created_at": (datetime.now() - timedelta(hours=3)).isoformat(),
            "last_updated": (datetime.now() - timedelta(hours=3)).isoformat(),
        },
        {
            "symbol": "SOLUSDT",
            "direction": "short",
            "order_type": "MARKET",
            "timestamp": (datetime.now() - timedelta(hours=4)).isoformat(),
            "execution_timestamp": (datetime.now() - timedelta(hours=4)).isoformat(),
            "entry_price": 98.50,
            "quantity": 1.0152,
            "trade_value_usdt": 100.00,
            "stop_loss_price": 101.00,
            "take_profit_price": 96.00,
            "sl_distance": 2.50,
            "tp_distance": 2.50,
            "risk_reward_ratio": 1.0,
            "poi_zone": {
                "low": 100.50,
                "high": 102.50,
                "type": "resistance",
                "confidence": 0.8,
                "size_percent": 2.03,
                "origin_candle": {
                    "timestamp": (datetime.now() - timedelta(hours=5)).isoformat(),
                    "open": 101.00,
                    "high": 102.50,
                    "low": 100.50,
                    "close": 101.50,
                    "volume": 750000.0
                },
                "raw_low": 100.50,
                "raw_high": 102.50
            },
            "poi_zone_low": 100.50,
            "poi_zone_high": 102.50,
            "poi_zone_size_percent": 2.03,
            "poi_zone_type": "resistance",
            "market_structure": "bearish",
            "swing_highs": [{"index": 8, "price": 102.00}, {"index": 18, "price": 101.50}],
            "swing_lows": [{"index": 5, "price": 97.00}, {"index": 15, "price": 98.00}],
            "candles_analyzed": 70,
            "pattern_candle": {
                "timestamp": (datetime.now() - timedelta(hours=4, minutes=15)).isoformat(),
                "open": 100.00,
                "high": 101.50,
                "low": 97.50,
                "close": 98.50,
                "volume": 750000.0
            },
            "pattern_sl_price": 101.50,
            "pattern_timestamp": (datetime.now() - timedelta(hours=4, minutes=15)).isoformat(),
            "market_price_at_execution": 98.50,
            "slippage_percent": 0.0,
            "order_id": f"dummy_sol_{random.randint(1000, 9999)}",
            "order_status": "filled",
            "exchange": "CoinDCX Futures",
            "leverage": 1,
            "service": "smart_money_execution",
            "service_version": "C_v1.0",
            "config": {
                "timeframe": "15m",
                "candles_required": 10,
                "pattern_detection_lookback": 3,
                "confirmation_margin_percent": 0.0015,
                "wick_respect_tolerance": 0.0,
                "tp_multiplier": 1.0
            },
            "trend_direction": "bearish",
            "pattern_type": "reversal",
            "zone_touch_type": "A(in_zone) B(in_zone)",
            "unrealized_pnl": -75.75,
            "realized_pnl": 0.0,
            "status": "open",
            "exit_reason": None,
            "created_at": (datetime.now() - timedelta(hours=4)).isoformat(),
            "last_updated": (datetime.now() - timedelta(hours=4)).isoformat(),
        },
        {
            "symbol": "DOTUSDT",
            "direction": "long",
            "order_type": "MARKET",
            "timestamp": (datetime.now() - timedelta(hours=5)).isoformat(),
            "execution_timestamp": (datetime.now() - timedelta(hours=5)).isoformat(),
            "entry_price": 4.875,
            "quantity": 20.5128,
            "trade_value_usdt": 100.00,
            "stop_loss_price": 4.800,
            "take_profit_price": 5.000,
            "sl_distance": 0.075,
            "tp_distance": 0.125,
            "risk_reward_ratio": 1.67,
            "poi_zone": {
                "low": 4.820,
                "high": 4.880,
                "type": "support",
                "confidence": 0.8,
                "size_percent": 1.24,
                "origin_candle": {
                    "timestamp": (datetime.now() - timedelta(hours=6)).isoformat(),
                    "open": 4.825,
                    "high": 4.850,
                    "low": 4.815,
                    "close": 4.820,
                    "volume": 1800000.0
                },
                "raw_low": 4.815,
                "raw_high": 4.850
            },
            "poi_zone_low": 4.820,
            "poi_zone_high": 4.880,
            "poi_zone_size_percent": 1.24,
            "poi_zone_type": "support",
            "market_structure": "bullish",
            "swing_highs": [{"index": 25, "price": 4.850}, {"index": 35, "price": 4.870}],
            "swing_lows": [{"index": 20, "price": 4.790}, {"index": 30, "price": 4.810}],
            "candles_analyzed": 70,
            "pattern_candle": {
                "timestamp": (datetime.now() - timedelta(hours=5, minutes=15)).isoformat(),
                "open": 4.820,
                "high": 4.875,
                "low": 4.815,
                "close": 4.875,
                "volume": 1800000.0
            },
            "pattern_sl_price": 4.815,
            "pattern_timestamp": (datetime.now() - timedelta(hours=5, minutes=15)).isoformat(),
            "market_price_at_execution": 4.875,
            "slippage_percent": 0.0,
            "order_id": f"dummy_dot_{random.randint(1000, 9999)}",
            "order_status": "filled",
            "exchange": "CoinDCX Futures",
            "leverage": 1,
            "service": "smart_money_execution",
            "service_version": "C_v1.0",
            "config": {
                "timeframe": "15m",
                "candles_required": 10,
                "pattern_detection_lookback": 3,
                "confirmation_margin_percent": 0.0015,
                "wick_respect_tolerance": 0.0,
                "tp_multiplier": 1.0
            },
            "trend_direction": "bullish",
            "pattern_type": "reversal",
            "zone_touch_type": "A(in_zone) B(in_zone)",
            "unrealized_pnl": 2.56,
            "realized_pnl": 0.0,
            "status": "open",
            "exit_reason": None,
            "created_at": (datetime.now() - timedelta(hours=5)).isoformat(),
            "last_updated": (datetime.now() - timedelta(hours=5)).isoformat(),
        }
    ]

    # Insert each trade
    for i, trade in enumerate(dummy_trades, 1):
        success = await mongodb.save_order_execution(trade)
        if success:
            print(f"✅ Inserted dummy trade {i}/5: {trade['symbol']} {trade['direction'].upper()} - ${trade['entry_price']}")
        else:
            print(f"❌ Failed to insert dummy trade {i}/5: {trade['symbol']}")

    # Close connection
    await mongodb.close()

    print("\n🎯 Dummy data insertion complete!")
    print("📊 You can now query MongoDB to see the inserted trades.")


if __name__ == "__main__":
    asyncio.run(insert_dummy_trades())
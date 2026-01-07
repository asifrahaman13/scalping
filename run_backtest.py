#!/usr/bin/env python3
"""
Backtesting script for Volume Profile Strategy

Usage:
    python run_backtest.py                    # Run backtest for all symbols in config
    python run_backtest.py --symbol BTCUSDT   # Run backtest for specific symbol
    python run_backtest.py --symbol BTCUSDT --days 30  # Run for last 30 days
    python run_backtest.py --symbol BTCUSDT --start 2024-01-01 --end 2024-01-31
"""

import asyncio
import argparse
import sys
from pathlib import Path
from datetime import datetime, timedelta
from typing import Optional
import yaml
import pandas as pd

# Add src to path
sys.path.insert(0, str(Path(__file__).parent / "src"))

from bot.core.logger import setup_logger
from bot.exchange.coindcx_api import CoinDCXAPI
from bot.indicators.volume_profile import VolumeProfile
from bot.indicators.atr import ATR
from bot.backtesting.backtester import Backtester
from bot.backtesting.shared_balance import SharedBalance
from dotenv import load_dotenv
import os


def load_config(config_path: str = "config.yaml") -> dict:
    """Load configuration from YAML file."""
    with open(config_path, "r") as f:
        return yaml.safe_load(f)


async def fetch_historical_data(
    api: CoinDCXAPI,
    symbol: str,
    interval: str,
    days: Optional[int] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    limit: int = 1000,
) -> Optional[pd.DataFrame]:
    """
    Fetch historical candle data for backtesting.

    Args:
        api: CoinDCX API instance
        symbol: Trading symbol (e.g., 'BTCUSDT')
        interval: Timeframe (e.g., '15m')
        days: Number of days to fetch (if start_date/end_date not provided)
        start_date: Start date in ISO format (YYYY-MM-DD)
        end_date: End date in ISO format (YYYY-MM-DD)
        limit: Maximum number of candles to fetch

    Returns:
        DataFrame with OHLCV data
    """
    # Calculate time range
    if start_date and end_date:
        start_dt = pd.to_datetime(start_date)
        end_dt = pd.to_datetime(end_date)
        start_timestamp_ms = int(start_dt.timestamp() * 1000)
        end_timestamp_ms = int(end_dt.timestamp() * 1000)
    elif days:
        end_dt = datetime.now()
        start_dt = end_dt - timedelta(days=days)
        start_timestamp_ms = int(start_dt.timestamp() * 1000)
        end_timestamp_ms = int(end_dt.timestamp() * 1000)
    else:
        # Default: fetch last 30 days
        end_dt = datetime.now()
        start_dt = end_dt - timedelta(days=30)
        start_timestamp_ms = int(start_dt.timestamp() * 1000)
        end_timestamp_ms = int(end_dt.timestamp() * 1000)

    print(f"📊 Fetching historical data for {symbol}...")
    print(f"   Timeframe: {interval}")
    print(
        f"   Period: {start_dt.strftime('%Y-%m-%d')} to {end_dt.strftime('%Y-%m-%d')}"
    )

    # Fetch data
    df = await api.get_klines(
        pair=symbol,
        interval=interval,
        limit=limit,
        start_time=start_timestamp_ms,
        end_time=end_timestamp_ms,
    )

    if df is None or df.empty:
        print(f"❌ Failed to fetch data for {symbol}")
        return None

    print(f"✅ Fetched {len(df)} candles for {symbol}")
    print(f"   Date range: {df.index[0]} to {df.index[-1]}")

    return df


def print_results(results: dict, symbol: str):
    """Print backtest results in a formatted way."""
    print("\n" + "=" * 80)
    print(f"📊 BACKTEST RESULTS: {symbol}")
    print("=" * 80)
    print(f"Total Trades: {results['total_trades']}")
    print(f"Winning Trades: {results['winning_trades']}")
    print(f"Losing Trades: {results['losing_trades']}")
    print(f"Win Rate: {results['win_rate']:.2f}%")
    print(f"\nInitial Balance: ${results['initial_balance']:,.2f}")
    print(f"Final Balance: ${results['final_balance']:,.2f}")
    print(f"Total P&L: ${results['total_pnl']:,.2f}")
    print(f"Return: {results['return_percent']:+.2f}%")
    print(f"\nMax Drawdown: {results['max_drawdown']:.2f}%")
    print(f"Average Win: ${results['avg_win']:,.2f}")
    print(f"Average Loss: ${results['avg_loss']:,.2f}")
    print(f"Profit Factor: {results['profit_factor']:.2f}")
    print("=" * 80)


async def run_backtest(
    symbol: str,
    config: dict,
    logger,
    indicators: dict,
    days: Optional[int] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    use_shared_balance: bool = False,
    shared_balance: Optional[SharedBalance] = None,
):
    """Run backtest for a single symbol."""
    # Initialize API (needed for fetching historical data)
    api_key = os.getenv("COINDCX_API_KEY", "")
    api_secret = os.getenv("COINDCX_API_SECRET", "")
    base_url = config.get("exchange", {}).get("base_url", "https://api.coindcx.com")

    # For backtesting, we only need public API access (no auth required for historical data)
    # But we'll still initialize the API client
    api = CoinDCXAPI(
        api_key=api_key or "dummy_key",
        api_secret=api_secret or "dummy_secret",
        base_url=base_url,
        logger=logger,
        use_futures=True,
        config=config,
    )

    # Get strategy timeframe
    strategy_config = config.get("strategy", {}).get("volume_profile_strategy", {})
    timeframe = strategy_config.get("analysis_timeframe", "15m")
    analysis_candles = strategy_config.get("analysis_candles", 240)

    # Fetch historical data
    df = await fetch_historical_data(
        api=api,
        symbol=symbol,
        interval=timeframe,
        days=days,
        start_date=start_date,
        end_date=end_date,
        limit=analysis_candles + 100,  # Fetch extra candles for safety
    )

    if df is None or df.empty:
        logger.error(f"❌ No data fetched for {symbol}")
        return None

    if len(df) < 100:
        logger.warning(
            f"⚠️  Insufficient data for {symbol}: {len(df)} candles (need at least 100)"
        )
        return None

    # Initialize backtester
    backtester = Backtester(config, logger, indicators)

    # Run backtest
    results = backtester.run(
        symbol=symbol,
        df=df,
        start_date=start_date,
        end_date=end_date,
        shared_balance=shared_balance,
    )

    return results


async def main():
    """Main backtesting function."""
    parser = argparse.ArgumentParser(
        description="Run backtest for Volume Profile Strategy"
    )
    parser.add_argument(
        "--symbol",
        type=str,
        help="Trading symbol to backtest (e.g., BTCUSDT). If not provided, uses all symbols from config.",
    )
    parser.add_argument(
        "--days",
        type=int,
        help="Number of days of historical data to fetch (default: 30)",
    )
    parser.add_argument(
        "--start",
        type=str,
        help="Start date in ISO format (YYYY-MM-DD)",
    )
    parser.add_argument(
        "--end",
        type=str,
        help="End date in ISO format (YYYY-MM-DD)",
    )
    parser.add_argument(
        "--config",
        type=str,
        default="config.yaml",
        help="Path to config file (default: config.yaml)",
    )
    parser.add_argument(
        "--multi-symbol",
        action="store_true",
        help="Run backtest for multiple symbols with shared balance",
    )

    args = parser.parse_args()

    # Load config
    config = load_config(args.config)

    # Setup logger
    log_config = config.get("logging", {})
    logger = setup_logger(
        name="backtest",
        log_level=log_config.get("level", "INFO"),
        log_file=log_config.get("file", "logs/backtest.log"),
    )

    logger.info("=" * 80)
    logger.info("🚀 Starting Volume Profile Strategy Backtest")
    logger.info("=" * 80)

    # Load environment variables
    load_dotenv()

    # Initialize indicators
    indicators = {
        "volume_profile": VolumeProfile(logger=logger),
        "atr": ATR(config),
    }

    # Get symbols to backtest
    if args.symbol:
        symbols = [args.symbol]
    else:
        # Use symbols from config
        market_config = config.get("market", {})
        symbols = market_config.get("symbols", ["BTCUSDT"])
        logger.info(f"📋 Using {len(symbols)} symbol(s) from config")

    # Initialize shared balance if multi-symbol mode
    shared_balance = None
    if args.multi_symbol and len(symbols) > 1:
        # Get initial balance from config (check both backtesting and trading sections)
        backtest_config = config.get("backtesting", {})
        initial_balance = backtest_config.get("initial_balance", None)
        if initial_balance is None and "trading" in config:
            initial_balance = config["trading"].get("backtest_initial_balance", 10000.0)
        if initial_balance is None:
            initial_balance = 10000.0  # Final fallback
        shared_balance = SharedBalance(initial_balance, logger)
        logger.info(
            f"💰 Shared balance mode: ${initial_balance:,.2f} across {len(symbols)} symbols"
        )

    # Run backtests
    all_results = []
    for symbol in symbols:
        logger.info(f"\n{'=' * 80}")
        logger.info(f"📈 Backtesting {symbol}")
        logger.info(f"{'=' * 80}")

        try:
            results = await run_backtest(
                symbol=symbol,
                config=config,
                logger=logger,
                indicators=indicators,
                days=args.days,
                start_date=args.start,
                end_date=args.end,
                use_shared_balance=args.multi_symbol,
                shared_balance=shared_balance,
            )

            if results:
                all_results.append((symbol, results))
                print_results(results, symbol)
            else:
                logger.warning(f"⚠️  No results for {symbol}")
        except Exception as e:
            logger.error(f"❌ Error backtesting {symbol}: {e}")
            import traceback

            logger.debug(traceback.format_exc())

    # Print summary if multiple symbols
    if len(all_results) > 1:
        print("\n" + "=" * 80)
        print("📊 SUMMARY - ALL SYMBOLS")
        print("=" * 80)
        total_trades = sum(r["total_trades"] for _, r in all_results)
        total_pnl = sum(r["total_pnl"] for _, r in all_results)
        total_initial = sum(r["initial_balance"] for _, r in all_results)
        total_final = sum(r["final_balance"] for _, r in all_results)

        print(f"Total Symbols: {len(all_results)}")
        print(f"Total Trades: {total_trades}")
        print(f"Total Initial Balance: ${total_initial:,.2f}")
        print(f"Total Final Balance: ${total_final:,.2f}")
        print(f"Total P&L: ${total_pnl:,.2f}")
        if total_initial > 0:
            total_return = ((total_final - total_initial) / total_initial) * 100
            print(f"Total Return: {total_return:+.2f}%")
        print("=" * 80)

        # Print per-symbol summary
        print("\nPer-Symbol Summary:")
        for symbol, results in all_results:
            print(
                f"  {symbol:12s} | Trades: {results['total_trades']:3d} | "
                f"Win Rate: {results['win_rate']:5.1f}% | "
                f"P&L: ${results['total_pnl']:8,.2f} | "
                f"Return: {results['return_percent']:6.2f}%"
            )

    logger.info("\n✅ Backtest completed!")


if __name__ == "__main__":
    asyncio.run(main())

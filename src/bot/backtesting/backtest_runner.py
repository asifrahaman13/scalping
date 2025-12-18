"""
Backtest runner script for aggressive scalping strategy.

Usage:
    python -m bot.backtesting.backtest_runner --symbol BTCUSDT --days 30
    python -m bot.backtesting.backtest_runner --symbols BTCUSDT ETHUSDT --start-date 2024-01-01 --end-date 2024-01-31
"""

import asyncio
import sys
import argparse
from pathlib import Path
from datetime import datetime, timedelta
from typing import List, Optional
import yaml
import pandas as pd

# Add src to path
sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from bot.backtesting.backtester import Backtester
from bot.core.logger import setup_logger
from bot.exchange.coindcx_api import CoinDCXAPI


class BacktestRunner:
    """Runner for backtesting the aggressive scalping strategy."""

    def __init__(self, config_path: str = "config.yaml"):
        """Initialize backtest runner."""
        # Load config
        self.config_path = config_path
        self.config = self._load_config()

        # Setup logger
        log_config = self.config.get("logging", {})
        self.logger = setup_logger(
            name="backtest",
            log_level=log_config.get("level", "INFO"),
            log_file=None,  # Don't log to file for backtests
        )

        # Initialize API (for fetching historical data)
        import os
        from dotenv import load_dotenv

        load_dotenv()
        api_key = os.getenv("COINDCX_API_KEY", "")
        api_secret = os.getenv("COINDCX_API_SECRET", "")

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

        # Initialize backtester
        self.backtester = Backtester(self.config, logger=self.logger)

    def _load_config(self) -> dict:
        """Load configuration from YAML file."""
        config_path = Path(self.config_path)
        if not config_path.exists():
            raise FileNotFoundError(f"Config file not found: {config_path}")

        with open(config_path, "r") as f:
            return yaml.safe_load(f)

    async def _get_historical_data(
        self, symbol: str, interval: str, days: int
    ) -> Optional[pd.DataFrame]:
        """Get historical data for backtesting."""
        try:
            # Calculate start time
            end_time = datetime.now()
            start_time = end_time - timedelta(days=days)

            # Convert to milliseconds
            start_ms = int(start_time.timestamp() * 1000)
            end_ms = int(end_time.timestamp() * 1000)

            # Fetch data
            df = await self.api.get_klines(
                symbol, interval, start_time=start_ms, end_time=end_ms, limit=5000
            )

            if df is None or df.empty:
                self.logger.warning(f"No data for {symbol} {interval}")
                return None

            return df

        except Exception as e:
            self.logger.error(f"Error fetching historical data for {symbol}: {e}")
            return None

    async def run_backtest(
        self,
        symbols: List[str],
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
        days: Optional[int] = None,
    ) -> None:
        """
        Run backtest for given symbols.

        Args:
            symbols: List of symbols to backtest
            start_date: Start date (if None, uses days)
            end_date: End date (if None, uses now)
            days: Number of days to backtest (if start_date/end_date not provided)
        """
        if days and not start_date:
            end_date = datetime.now()
            start_date = end_date - timedelta(days=days)

        if not start_date or not end_date:
            raise ValueError("Must provide either (start_date, end_date) or days")

        self.logger.info(
            f"Starting backtest from {start_date.date()} to {end_date.date()}"
        )
        self.logger.info(f"Symbols: {', '.join(symbols)}")

        all_results = []

        for symbol in symbols:
            self.logger.info(f"\n{'=' * 60}")
            self.logger.info(f"Backtesting {symbol}...")
            self.logger.info(f"{'=' * 60}")

            try:
                # Get historical data
                self.logger.info("Fetching historical data...")
                df_5m = await self._get_historical_data(symbol, "5m", days or 30)
                df_1m = await self._get_historical_data(symbol, "1m", days or 30)

                if df_5m is None or df_1m is None:
                    self.logger.warning(f"Skipping {symbol}: Insufficient data")
                    continue

                # Get profile timeframe
                profile_timeframe = (
                    self.config.get("strategy", {})
                    .get("aggressive_scalping", {})
                    .get("profile_timeframe", "5m")
                )

                df_profile = None
                if profile_timeframe != "5m":
                    df_profile = await self._get_historical_data(
                        symbol, profile_timeframe, days or 30
                    )

                # Run backtest
                results = self.backtester.run_backtest(
                    symbol=symbol,
                    df_5m=df_5m,
                    df_1m=df_1m,
                    df_profile=df_profile,
                    start_date=start_date,
                    end_date=end_date,
                )

                # Print results
                self.backtester.print_results(results, symbol)
                all_results.append((symbol, results))

                # Small delay between symbols
                await asyncio.sleep(1)

            except Exception as e:
                self.logger.error(f"Error backtesting {symbol}: {e}")
                import traceback

                self.logger.debug(traceback.format_exc())

        # Print summary
        if all_results:
            self._print_summary(all_results)

        # Close API
        await self.api.close()

    def _print_summary(self, results: List[tuple]) -> None:
        """Print summary of all backtest results."""
        print(f"\n{'=' * 60}")
        print("BACKTEST SUMMARY")
        print(f"{'=' * 60}")

        total_trades = sum(r.total_trades for _, r in results)
        total_wins = sum(r.winning_trades for _, r in results)
        total_pnl = sum(r.total_pnl for _, r in results)

        # Use single shared initial balance (as if all symbols share one account)
        # Get initial balance from first result (all should be the same)
        shared_initial_balance = results[0][1].initial_balance if results else 10000.0
        shared_final_balance = shared_initial_balance + total_pnl
        total_return = (
            (total_pnl / shared_initial_balance * 100)
            if shared_initial_balance > 0
            else 0.0
        )

        # Separate symbols with trades from those without
        symbols_with_trades = [(s, r) for s, r in results if r.total_trades > 0]
        symbols_without_trades = [(s, r) for s, r in results if r.total_trades == 0]

        print("\nOverall Performance:")
        print(f"  Symbols Tested:      {len(results)}")
        print(f"  Symbols with Trades: {len(symbols_with_trades)}")
        print(f"  Total Trades:        {total_trades}")
        print(f"  Total Wins:          {total_wins}")
        print(
            f"  Overall Win Rate:    {(total_wins / total_trades * 100) if total_trades > 0 else 0:.1f}%"
        )
        print("\n💰 Account Performance (Shared Balance):")
        print(f"  Initial Balance:    ${shared_initial_balance:,.2f}")
        print(f"  Total P&L:          ${total_pnl:,.2f}")
        print(f"  Final Balance:      ${shared_final_balance:,.2f}")
        print(f"  Total Return:       {total_return:+.2f}%")

        if symbols_with_trades:
            print("\nSymbols with Trades:")
            for symbol, result in symbols_with_trades:
                print(
                    f"  {symbol:12} | Trades: {result.total_trades:3} | "
                    f"Win Rate: {result.win_rate * 100:5.1f}% | "
                    f"P&L: ${result.total_pnl:8,.2f} | "
                    f"Return: {result.total_pnl_percent:+6.2f}% | "
                    f"PF: {result.profit_factor:4.2f}"
                )

        if len(symbols_without_trades) > 0 and len(symbols_without_trades) <= 20:
            print(f"\nSymbols with No Trades ({len(symbols_without_trades)}):")
            symbols_only = [s for s, _ in symbols_without_trades]
            # Print in columns
            for i in range(0, len(symbols_only), 4):
                row = symbols_only[i : i + 4]
                print(f"  {' | '.join(f'{s:12}' for s in row)}")
        elif len(symbols_without_trades) > 20:
            print(
                f"\nSymbols with No Trades: {len(symbols_without_trades)} (too many to list)"
            )

        print(f"{'=' * 60}\n")


async def main():
    """Main entry point."""
    parser = argparse.ArgumentParser(
        description="Backtest aggressive scalping strategy"
    )
    parser.add_argument(
        "--symbol",
        type=str,
        help="Single symbol to backtest (e.g., BTCUSDT)",
    )
    parser.add_argument(
        "--symbols",
        type=str,
        nargs="+",
        help="Multiple symbols to backtest",
    )
    parser.add_argument(
        "--start-date",
        type=str,
        help="Start date (YYYY-MM-DD)",
    )
    parser.add_argument(
        "--end-date",
        type=str,
        help="End date (YYYY-MM-DD)",
    )
    parser.add_argument(
        "--days",
        type=int,
        default=30,
        help="Number of days to backtest (default: 30)",
    )
    parser.add_argument(
        "--config",
        type=str,
        default="config.yaml",
        help="Path to config file (default: config.yaml)",
    )

    args = parser.parse_args()

    # Determine symbols
    symbols = []
    if args.symbol:
        symbols = [args.symbol]
    elif args.symbols:
        symbols = args.symbols
    else:
        # Load from config
        with open(args.config, "r") as f:
            config = yaml.safe_load(f)
            symbols = config.get("market", {}).get("symbols", ["BTCUSDT"])

    # Parse dates
    start_date = None
    end_date = None
    if args.start_date:
        start_date = datetime.strptime(args.start_date, "%Y-%m-%d")
    if args.end_date:
        end_date = datetime.strptime(args.end_date, "%Y-%m-%d")

    # Run backtest
    runner = BacktestRunner(config_path=args.config)
    await runner.run_backtest(
        symbols=symbols,
        start_date=start_date,
        end_date=end_date,
        days=args.days if not start_date else None,
    )


if __name__ == "__main__":
    asyncio.run(main())

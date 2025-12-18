"""
Backtesting engine for aggressive scalping strategy.

Simulates trading on historical data and generates performance metrics.
"""

import pandas as pd
import numpy as np
from typing import Dict, List, Optional, Tuple
from datetime import datetime
import logging
from dataclasses import dataclass, field
from collections import defaultdict

from bot.strategies.aggressive_scalping import AggressiveScalpingStrategy
from bot.core.risk_manager import RiskManager


@dataclass
class Trade:
    """Represents a single trade."""

    symbol: str
    side: str  # 'long' or 'short'
    entry_price: float
    entry_time: datetime
    exit_price: Optional[float] = None
    exit_time: Optional[datetime] = None
    exit_reason: Optional[str] = None  # 'stop_loss', 'take_profit', 'trailing_stop'
    stop_loss: float = 0.0
    take_profit: float = 0.0
    quantity: float = 0.0
    pnl: float = 0.0
    pnl_percent: float = 0.0
    confidence: float = 0.0
    session: Optional[str] = None  # 'london', 'new_york', or None


@dataclass
class BacktestResults:
    """Backtest performance results."""

    start_date: datetime
    end_date: datetime
    initial_balance: float
    final_balance: float
    total_trades: int
    winning_trades: int
    losing_trades: int
    win_rate: float
    total_pnl: float
    total_pnl_percent: float
    profit_factor: float
    max_drawdown: float
    max_drawdown_percent: float
    sharpe_ratio: float
    average_win: float
    average_loss: float
    largest_win: float
    largest_loss: float
    trades: List[Trade] = field(default_factory=list)
    equity_curve: List[Tuple[datetime, float]] = field(default_factory=list)
    daily_pnl: Dict[str, float] = field(default_factory=dict)
    symbol_stats: Dict[str, Dict] = field(default_factory=dict)


class Backtester:
    """
    Backtesting engine for aggressive scalping strategy.

    Simulates trading on historical data and tracks performance metrics.
    """

    def __init__(self, config: dict, logger: Optional[logging.Logger] = None):
        """
        Initialize backtester.

        Args:
            config: Bot configuration dict
            logger: Optional logger instance
        """
        self.config = config
        self.logger = logger or logging.getLogger(__name__)

        # Initialize strategy
        self.strategy = AggressiveScalpingStrategy(config, logger=self.logger)

        # Initialize risk manager
        self.risk_manager = RiskManager(config)

        # Trading config
        self.trading_config = config.get("trading", {})
        self.initial_balance = self.trading_config.get(
            "backtest_initial_balance", 10000.0
        )
        self.max_positions = self.trading_config.get("max_open_positions", 1)

        # Results storage
        self.balance = self.initial_balance
        self.open_trades: Dict[str, Trade] = {}
        self.closed_trades: List[Trade] = []
        self.equity_curve: List[Tuple[datetime, float]] = []

        # Session tracking
        self.signals_skipped_session = 0

    def _calculate_position_size(
        self, entry_price: float, stop_loss: float, side: str
    ) -> float:
        """Calculate position size based on risk management."""
        position_data = self.risk_manager.calculate_position_size(
            account_balance=self.balance,
            entry_price=entry_price,
            stop_loss=stop_loss,
            side=side,
            currency="USDT",
            usdt_rate=1.0,
        )
        return position_data["size"]

    def _check_trade_exit(
        self, trade: Trade, current_price: float, current_time: datetime
    ) -> Optional[str]:
        """
        Check if trade should be exited.

        Returns:
            Exit reason ('stop_loss', 'take_profit', 'trailing_stop') or None
        """
        if trade.side == "long":
            if current_price <= trade.stop_loss:
                return "stop_loss"
            elif current_price >= trade.take_profit:
                return "take_profit"
        else:  # short
            if current_price >= trade.stop_loss:
                return "stop_loss"
            elif current_price <= trade.take_profit:
                return "take_profit"

        return None

    def _close_trade(
        self, trade: Trade, exit_price: float, exit_time: datetime, exit_reason: str
    ) -> None:
        """Close a trade and update balance."""
        # Calculate P&L
        if trade.side == "long":
            pnl = (exit_price - trade.entry_price) * trade.quantity
            pnl_percent = ((exit_price - trade.entry_price) / trade.entry_price) * 100
        else:  # short
            pnl = (trade.entry_price - exit_price) * trade.quantity
            pnl_percent = ((trade.entry_price - exit_price) / trade.entry_price) * 100

        trade.exit_price = exit_price
        trade.exit_time = exit_time
        trade.exit_reason = exit_reason
        trade.pnl = pnl
        trade.pnl_percent = pnl_percent

        # Update balance
        self.balance += pnl

        # Remove from open trades
        if trade.symbol in self.open_trades:
            del self.open_trades[trade.symbol]

        # Add to closed trades
        self.closed_trades.append(trade)

        # Update equity curve
        self.equity_curve.append((exit_time, self.balance))

    def _can_open_position(self, symbol: str) -> bool:
        """Check if we can open a new position."""
        if len(self.open_trades) >= self.max_positions:
            return False
        if symbol in self.open_trades:
            return False
        return True

    def run_backtest(
        self,
        symbol: str,
        df_5m: pd.DataFrame,
        df_1m: pd.DataFrame,
        df_profile: Optional[pd.DataFrame] = None,
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
    ) -> BacktestResults:
        """
        Run backtest on historical data.

        Args:
            symbol: Trading symbol
            df_5m: 5-minute candles
            df_1m: 1-minute candles
            df_profile: Optional profile timeframe candles
            start_date: Start date for backtest (if None, uses data start)
            end_date: End date for backtest (if None, uses data end)

        Returns:
            BacktestResults object with performance metrics
        """
        # Filter data by date range if provided
        if start_date:
            df_5m = df_5m[df_5m.index >= start_date]
            df_1m = df_1m[df_1m.index >= start_date]
            if df_profile is not None:
                df_profile = df_profile[df_profile.index >= start_date]

        if end_date:
            df_5m = df_5m[df_5m.index <= end_date]
            df_1m = df_1m[df_1m.index <= end_date]
            if df_profile is not None:
                df_profile = df_profile[df_profile.index <= end_date]

        if len(df_5m) < 100 or len(df_1m) < 100:
            self.logger.warning(f"[{symbol}] Insufficient data for backtest")
            return self._create_empty_results(start_date, end_date)

        # Calculate VWAP for 1-minute data (rolling VWAP)
        df_1m = self._add_vwap(df_1m)

        # Reset state
        self.balance = self.initial_balance
        self.open_trades = {}
        self.closed_trades = []
        self.equity_curve = [(df_1m.index[0], self.initial_balance)]
        self.signals_skipped_session = 0

        # Log session filter info
        self.logger.info(
            f"[{symbol}] Starting backtest with session filter: "
            f"London (08:00-16:30 UTC), New York (13:30-20:00 UTC)"
        )

        # Get unique timestamps from 1-minute data (more granular)
        timestamps = df_1m.index.unique()
        timestamps = sorted(timestamps)

        # Process each timestamp
        for i, timestamp in enumerate(timestamps):
            # Get data up to current timestamp
            df_5m_current = df_5m[df_5m.index <= timestamp]
            df_1m_current = df_1m[df_1m.index <= timestamp]

            if len(df_5m_current) < 50 or len(df_1m_current) < 50:
                continue

            # Get current price
            current_price = df_1m_current.iloc[-1]["close"]

            # Check existing trades for exit
            for trade_symbol, trade in list(self.open_trades.items()):
                exit_reason = self._check_trade_exit(trade, current_price, timestamp)
                if exit_reason:
                    self._close_trade(trade, current_price, timestamp, exit_reason)

            # Try to generate new signal
            if self._can_open_position(symbol):
                # Get profile data up to current timestamp
                df_profile_current = None
                if df_profile is not None:
                    df_profile_current = df_profile[df_profile.index <= timestamp]

                # Generate signal (pass timestamp for session checking during backtesting)
                signal = self.strategy.generate_signal(
                    symbol,
                    df_5m_current,
                    df_1m_current,
                    df_profile_current,
                    timestamp=timestamp,
                )

                if signal:
                    # Validate risk parameters
                    is_valid, error_msg = self.risk_manager.validate_risk_parameters(
                        signal["entry_price"],
                        signal["stop_loss"],
                        signal["take_profit"],
                        signal["side"],
                    )

                    if not is_valid:
                        self.logger.debug(
                            f"[{symbol}] ❌ Signal rejected by risk manager: {error_msg} "
                            f"(Entry={signal['entry_price']:.4f}, SL={signal['stop_loss']:.4f}, TP={signal['take_profit']:.4f})"
                        )
                        continue

                    # Calculate position size
                    quantity = self._calculate_position_size(
                        signal["entry_price"],
                        signal["stop_loss"],
                        signal["side"],
                    )

                    # Check minimum trade size
                    min_trade_size = self.config.get("market", {}).get(
                        "min_trade_size", 10
                    )
                    notional_value = signal["entry_price"] * quantity

                    if notional_value < min_trade_size:
                        self.logger.debug(
                            f"[{symbol}] ❌ Signal rejected: trade size ${notional_value:.2f} "
                            f"below minimum ${min_trade_size:.2f}"
                        )
                        continue

                    # Open trade
                    trade = Trade(
                        symbol=symbol,
                        side=signal["side"],
                        entry_price=signal["entry_price"],
                        entry_time=timestamp,
                        stop_loss=signal["stop_loss"],
                        take_profit=signal["take_profit"],
                        quantity=quantity,
                        confidence=signal["confidence"],
                        session=signal.get("session"),  # Store session info
                    )

                    self.open_trades[symbol] = trade
                    self.equity_curve.append((timestamp, self.balance))
                    self.logger.info(
                        f"[{symbol}] 🚀🚀🚀 Trade opened: {signal['side'].upper()} @ {signal['entry_price']:.4f} "
                        f"Size={quantity:.4f} SL={signal['stop_loss']:.4f} TP={signal['take_profit']:.4f}"
                    )

        # Close any remaining open trades at the end
        final_price = df_1m.iloc[-1]["close"]
        final_time = df_1m.index[-1]
        for trade in list(self.open_trades.values()):
            self._close_trade(trade, final_price, final_time, "end_of_backtest")

        # Calculate results
        return self._calculate_results(
            start_date or df_1m.index[0], end_date or df_1m.index[-1]
        )

    def _add_vwap(self, df: pd.DataFrame) -> pd.DataFrame:
        """Add VWAP (Volume Weighted Average Price) to the dataframe."""
        if df.empty or "volume" not in df.columns:
            return df

        # VWAP = cumulative(typical_price * volume) / cumulative(volume)
        # Typical price = (high + low + close) / 3
        df = df.copy()
        df["typical_price"] = (df["high"] + df["low"] + df["close"]) / 3
        df["price_volume"] = df["typical_price"] * df["volume"]
        df["cum_price_volume"] = df["price_volume"].cumsum()
        df["cum_volume"] = df["volume"].cumsum()
        df["vwap"] = df["cum_price_volume"] / df["cum_volume"]

        return df

    def _create_empty_results(
        self, start_date: Optional[datetime], end_date: Optional[datetime]
    ) -> BacktestResults:
        """Create empty results when backtest cannot run."""
        return BacktestResults(
            start_date=start_date or datetime.now(),
            end_date=end_date or datetime.now(),
            initial_balance=self.initial_balance,
            final_balance=self.initial_balance,
            total_trades=0,
            winning_trades=0,
            losing_trades=0,
            win_rate=0.0,
            total_pnl=0.0,
            total_pnl_percent=0.0,
            profit_factor=0.0,
            max_drawdown=0.0,
            max_drawdown_percent=0.0,
            sharpe_ratio=0.0,
            average_win=0.0,
            average_loss=0.0,
            largest_win=0.0,
            largest_loss=0.0,
        )

    def _calculate_results(
        self, start_date: datetime, end_date: datetime
    ) -> BacktestResults:
        """Calculate performance metrics from closed trades."""
        if not self.closed_trades:
            return self._create_empty_results(start_date, end_date)

        # Basic stats
        total_trades = len(self.closed_trades)
        winning_trades = [t for t in self.closed_trades if t.pnl > 0]
        losing_trades = [t for t in self.closed_trades if t.pnl <= 0]

        win_rate = len(winning_trades) / total_trades if total_trades > 0 else 0.0

        total_pnl = sum(t.pnl for t in self.closed_trades)
        total_pnl_percent = (
            (self.balance - self.initial_balance) / self.initial_balance * 100
        )

        # Profit factor
        gross_profit = sum(t.pnl for t in winning_trades) if winning_trades else 0.0
        gross_loss = abs(sum(t.pnl for t in losing_trades)) if losing_trades else 0.0
        profit_factor = gross_profit / gross_loss if gross_loss > 0 else 0.0

        # Average win/loss
        average_win = (
            sum(t.pnl for t in winning_trades) / len(winning_trades)
            if winning_trades
            else 0.0
        )
        average_loss = (
            sum(t.pnl for t in losing_trades) / len(losing_trades)
            if losing_trades
            else 0.0
        )

        # Largest win/loss
        largest_win = max((t.pnl for t in winning_trades), default=0.0)
        largest_loss = min((t.pnl for t in losing_trades), default=0.0)

        # Calculate drawdown
        equity_values = [balance for _, balance in self.equity_curve]
        if equity_values:
            peak = equity_values[0]
            max_drawdown = 0.0
            max_drawdown_percent = 0.0

            for balance in equity_values:
                if balance > peak:
                    peak = balance
                drawdown = peak - balance
                drawdown_percent = (drawdown / peak) * 100 if peak > 0 else 0.0

                if drawdown > max_drawdown:
                    max_drawdown = drawdown
                    max_drawdown_percent = drawdown_percent
        else:
            max_drawdown = 0.0
            max_drawdown_percent = 0.0

        # Sharpe ratio (simplified)
        if len(self.closed_trades) > 1:
            returns = [t.pnl_percent for t in self.closed_trades]
            mean_return = np.mean(returns)
            std_return = np.std(returns)
            sharpe_ratio = (
                mean_return / std_return * np.sqrt(252) if std_return > 0 else 0.0
            )
        else:
            sharpe_ratio = 0.0

        # Daily P&L
        daily_pnl = defaultdict(float)
        for trade in self.closed_trades:
            if trade.exit_time:
                day_key = trade.exit_time.strftime("%Y-%m-%d")
                daily_pnl[day_key] += trade.pnl

        return BacktestResults(
            start_date=start_date,
            end_date=end_date,
            initial_balance=self.initial_balance,
            final_balance=self.balance,
            total_trades=total_trades,
            winning_trades=len(winning_trades),
            losing_trades=len(losing_trades),
            win_rate=win_rate,
            total_pnl=total_pnl,
            total_pnl_percent=total_pnl_percent,
            profit_factor=profit_factor,
            max_drawdown=max_drawdown,
            max_drawdown_percent=max_drawdown_percent,
            sharpe_ratio=sharpe_ratio,
            average_win=average_win,
            average_loss=average_loss,
            largest_win=largest_win,
            largest_loss=largest_loss,
            trades=self.closed_trades,
            equity_curve=self.equity_curve,
            daily_pnl=dict(daily_pnl),
        )

    def print_results(self, results: BacktestResults, symbol: str) -> None:
        """Print backtest results to console."""
        print(f"\n{'=' * 60}")
        print(f"BACKTEST RESULTS: {symbol}")
        print(f"{'=' * 60}")
        print(
            f"Period: {results.start_date.strftime('%Y-%m-%d')} to {results.end_date.strftime('%Y-%m-%d')}"
        )
        print("\nBalance:")
        print(f"  Initial: ${results.initial_balance:,.2f}")
        print(f"  Final:   ${results.final_balance:,.2f}")
        print(
            f"  P&L:     ${results.total_pnl:,.2f} ({results.total_pnl_percent:+.2f}%)"
        )
        print("\nTrades:")
        print(f"  Total:   {results.total_trades}")
        print(f"  Wins:    {results.winning_trades} ({results.win_rate * 100:.1f}%)")
        print(f"  Losses:  {results.losing_trades}")

        # Session breakdown
        if results.trades:
            london_trades = [t for t in results.trades if t.session == "london"]
            ny_trades = [t for t in results.trades if t.session == "new_york"]
            london_pnl = sum(t.pnl for t in london_trades)
            ny_pnl = sum(t.pnl for t in ny_trades)

            print("\nSession Breakdown:")
            print(
                f"  London Session:  {len(london_trades)} trades, P&L: ${london_pnl:,.2f}"
            )
            print(f"  New York Session: {len(ny_trades)} trades, P&L: ${ny_pnl:,.2f}")
            if results.total_trades > len(london_trades) + len(ny_trades):
                other = results.total_trades - len(london_trades) - len(ny_trades)
                print(f"  Other/Unknown:   {other} trades")

        print("\nPerformance:")
        print(f"  Profit Factor:  {results.profit_factor:.2f}")
        print(f"  Sharpe Ratio:   {results.sharpe_ratio:.2f}")
        print(
            f"  Max Drawdown:   ${results.max_drawdown:,.2f} ({results.max_drawdown_percent:.2f}%)"
        )
        print("\nWin/Loss Stats:")
        print(f"  Avg Win:  ${results.average_win:,.2f}")
        print(f"  Avg Loss: ${results.average_loss:,.2f}")
        print(f"  Largest Win:  ${results.largest_win:,.2f}")
        print(f"  Largest Loss: ${results.largest_loss:,.2f}")
        print(f"{'=' * 60}\n")

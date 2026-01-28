'use client';

import { useState } from 'react';
import {
  BarChart,
  Bar,
  XAxis,
  YAxis,
  Tooltip,
  ResponsiveContainer,
  Cell,
  ReferenceLine,
} from 'recharts';

interface Trade {
  _id: string;
  timestamp: string;
  symbol?: string;
  position_status?: string;
  direction?: string;
  pattern_type?: string;  // "swing_point" | "displacement" | "breakout_candle"
  entry_price?: number;
  stop_loss_price?: number;
  take_profit_price?: number;
  quantity?: number;
  trade_value_usdt?: number;
}

interface TradeSequenceChartProps {
  trades: Trade[];
}

interface TradeBar {
  index: number;
  value: number;
  pnl: number;
  pnlPercent: number;
  status: 'win' | 'loss';
  symbol: string;
  pattern_type?: string;  // "swing_point" | "displacement" | "breakout_candle"
  date: string;
  time: string;
}

type DisplayMode = 'usdt' | 'percent';

/**
 * Calculate P&L for a trade based on direction, entry, and exit prices
 * Returns both absolute P&L and percentage P&L
 */
function calculatePnL(trade: Trade): { pnl: number; pnlPercent: number } {
  const entry = trade.entry_price || 0;
  const tp = trade.take_profit_price || 0;
  const sl = trade.stop_loss_price || 0;
  const quantity = trade.quantity || 0;
  const direction = trade.direction?.toLowerCase() || 'long';
  const isWin = trade.position_status === 'win';

  if (!entry || !quantity) {
    // Fallback: use trade_value_usdt with estimated 1% gain/loss
    const tradeValue = trade.trade_value_usdt || 50;
    const pnl = isWin ? tradeValue * 0.01 : -tradeValue * 0.01;
    const pnlPercent = isWin ? 1 : -1;
    return { pnl, pnlPercent };
  }

  let pnl = 0;
  let pnlPercent = 0;
  
  if (direction === 'long') {
    // Long: Buy low, sell high
    if (isWin && tp) {
      pnl = (tp - entry) * quantity;
      pnlPercent = ((tp - entry) / entry) * 100;
    } else if (!isWin && sl) {
      pnl = (sl - entry) * quantity;
      pnlPercent = ((sl - entry) / entry) * 100;
    }
  } else {
    // Short: Sell high, buy low
    if (isWin && tp) {
      pnl = (entry - tp) * quantity;
      pnlPercent = ((entry - tp) / entry) * 100;
    } else if (!isWin && sl) {
      pnl = (entry - sl) * quantity;
      pnlPercent = ((entry - sl) / entry) * 100;
    }
  }

  return { pnl, pnlPercent };
}

export default function TradeSequenceChart({ trades }: TradeSequenceChartProps) {
  const [displayMode, setDisplayMode] = useState<DisplayMode>('usdt');

  // Filter to only closed trades (win or loss) and sort by timestamp
  const closedTrades = trades
    .filter((t) => t.position_status === 'win' || t.position_status === 'loss')
    .sort((a, b) => new Date(a.timestamp).getTime() - new Date(b.timestamp).getTime());

  // Format date/time in IST (backend stores UTC). Same convention as TradeDashboard.
  const formatToIST = (timestamp: string) => {
    try {
      const date = new Date(timestamp);
      const tz = 'Asia/Kolkata';
      const datePart = date.toLocaleDateString('en-IN', {
        timeZone: tz,
        day: 'numeric',
        month: 'short',
        year: 'numeric',
      });
      const timePart = date.toLocaleTimeString('en-IN', {
        timeZone: tz,
        hour: 'numeric',
        minute: '2-digit',
        second: '2-digit',
        hour12: true,
      });
      return { date: datePart, time: timePart };
    } catch {
      return { date: 'Unknown', time: '' };
    }
  };

  // Convert to bar data with both absolute and percentage P&L
  const barData: TradeBar[] = closedTrades.map((trade, index) => {
    const { pnl, pnlPercent } = calculatePnL(trade);
    const formatted = formatToIST(trade.timestamp);
    
    return {
      index: index + 1,
      value: displayMode === 'usdt' ? pnl : pnlPercent,
      pnl: pnl,
      pnlPercent: pnlPercent,
      status: trade.position_status as 'win' | 'loss',
      symbol: trade.symbol || 'Unknown',
      pattern_type: trade.pattern_type,
      date: formatted.date,
      time: formatted.time,
    };
  });

  // Take last 50 trades for display (or all if less)
  const displayData = barData.slice(-50);

  // Calculate cumulative P/L
  let cumulative = 0;
  const cumulativeData = displayData.map((bar) => {
    cumulative += bar.pnl;
    return { ...bar, cumulative };
  });

  // Calculate totals
  const totalPnL = displayData.reduce((sum, d) => sum + d.pnl, 0);
  const totalProfit = displayData.filter(d => d.pnl > 0).reduce((sum, d) => sum + d.pnl, 0);
  const totalLoss = displayData.filter(d => d.pnl < 0).reduce((sum, d) => sum + Math.abs(d.pnl), 0);
  
  // Calculate average percentages
  const avgWinPercent = displayData.filter(d => d.pnlPercent > 0).length > 0
    ? displayData.filter(d => d.pnlPercent > 0).reduce((sum, d) => sum + d.pnlPercent, 0) / displayData.filter(d => d.pnlPercent > 0).length
    : 0;
  const avgLossPercent = displayData.filter(d => d.pnlPercent < 0).length > 0
    ? displayData.filter(d => d.pnlPercent < 0).reduce((sum, d) => sum + Math.abs(d.pnlPercent), 0) / displayData.filter(d => d.pnlPercent < 0).length
    : 0;

  // Calculate Max Drawdown (maximum cumulative loss from peak)
  let peak = 0;
  let maxDrawdown = 0;
  let runningPnL = 0;
  for (const bar of displayData) {
    runningPnL += bar.pnl;
    if (runningPnL > peak) {
      peak = runningPnL;
    }
    const drawdown = peak - runningPnL;
    if (drawdown > maxDrawdown) {
      maxDrawdown = drawdown;
    }
  }

  // Calculate Max Winning Streak Profit
  let currentStreakProfit = 0;
  let maxWinStreakProfit = 0;
  for (const bar of displayData) {
    if (bar.status === 'win') {
      currentStreakProfit += bar.pnl;
      if (currentStreakProfit > maxWinStreakProfit) {
        maxWinStreakProfit = currentStreakProfit;
      }
    } else {
      currentStreakProfit = 0; // Reset on loss
    }
  }

  // Find max absolute value for Y-axis scaling
  const maxAbsValue = Math.max(
    ...displayData.map(d => Math.abs(displayMode === 'usdt' ? d.pnl : d.pnlPercent)),
    0.01 // minimum to avoid division by zero
  );

  const CustomTooltip = ({ active, payload }: any) => {
    if (active && payload && payload.length) {
      const data = payload[0].payload;
      return (
        <div className="bg-white border border-gray-200 rounded-lg shadow-lg p-3">
          <div className="flex items-center gap-2 mb-1">
            <span className={`text-lg`}>
              {data.status === 'win' ? '🟢' : '🔴'}
            </span>
            <span className={`font-semibold ${data.status === 'win' ? 'text-green-600' : 'text-red-600'}`}>
              {data.status.toUpperCase()}
            </span>
          </div>
          <p className="text-sm text-gray-900 font-medium">{data.symbol}</p>
          {data.pattern_type && (
            <p className="text-xs text-gray-600 mb-1">
              Pattern: <span className={`font-semibold ${
                data.pattern_type === 'swing_point'
                  ? 'text-purple-600'
                  : data.pattern_type === 'displacement'
                    ? 'text-orange-600'
                    : 'text-blue-600'
              }`}>
                {data.pattern_type === 'swing_point'
                  ? 'Swing Point'
                  : data.pattern_type === 'displacement'
                    ? 'Displacement'
                    : data.pattern_type === 'breakout_candle'
                      ? 'Breakout Candle'
                      : data.pattern_type}
              </span>
            </p>
          )}
          <p className={`text-lg font-bold ${data.pnl >= 0 ? 'text-green-600' : 'text-red-600'}`}>
            {data.pnl >= 0 ? '+' : ''}{data.pnl.toFixed(2)} USDT
          </p>
          <p className={`text-sm ${data.pnlPercent >= 0 ? 'text-green-500' : 'text-red-500'}`}>
            {data.pnlPercent >= 0 ? '+' : ''}{data.pnlPercent.toFixed(2)}%
          </p>
          <p className="text-xs text-gray-500 mt-1">{data.date} at {data.time}</p>
          <p className="text-xs text-gray-500">Trade #{data.index}</p>
        </div>
      );
    }
    return null;
  };

  if (closedTrades.length === 0) {
    return (
      <div className="bg-white rounded-lg shadow-sm border border-gray-200 p-6">
        <h3 className="text-lg font-semibold text-gray-900 mb-4">Trade Sequence</h3>
        <div className="flex items-center justify-center h-48">
          <div className="text-center">
            <div className="text-gray-400 text-4xl mb-2">📈</div>
            <div className="text-gray-500 text-sm">No closed trades to display</div>
          </div>
        </div>
      </div>
    );
  }

  // Count recent wins and losses
  const recentWins = displayData.filter(d => d.status === 'win').length;
  const recentLosses = displayData.filter(d => d.status === 'loss').length;

  return (
    <div className="bg-white rounded-lg shadow-sm border border-gray-200 p-6">
      <div className="flex items-center justify-between mb-4">
        <div>
          <h3 className="text-lg font-semibold text-gray-900">Trade Sequence</h3>
          <p className="text-xs text-gray-500">
            Last {displayData.length} trades • Bar height = {displayMode === 'usdt' ? 'P&L (USDT)' : 'P&L (%)'}
          </p>
        </div>
        
        <div className="flex items-center gap-4">
          {/* Toggle Switch */}
          <div className="flex items-center bg-gray-100 rounded-lg p-1">
            <button
              onClick={() => setDisplayMode('usdt')}
              className={`px-3 py-1 text-xs font-medium rounded-md transition-colors cursor-pointer ${
                displayMode === 'usdt'
                  ? 'bg-white text-gray-900 shadow-sm'
                  : 'text-gray-500 hover:text-gray-700'
              }`}
            >
              USDT
            </button>
            <button
              onClick={() => setDisplayMode('percent')}
              className={`px-3 py-1 text-xs font-medium rounded-md transition-colors cursor-pointer ${
                displayMode === 'percent'
                  ? 'bg-white text-gray-900 shadow-sm'
                  : 'text-gray-500 hover:text-gray-700'
              }`}
            >
              %
            </button>
          </div>

          {/* Stats */}
          <div className="flex items-center gap-2">
            <div className="text-center px-2 py-1 bg-green-50 rounded-lg">
              <span className="text-xs font-bold text-green-600">
                {displayMode === 'usdt' 
                  ? `+${totalProfit.toFixed(2)}` 
                  : `+${avgWinPercent.toFixed(2)}%`
                }
              </span>
              <span className="text-xs text-gray-500 ml-1">({recentWins}W)</span>
            </div>
            <div className="text-center px-2 py-1 bg-red-50 rounded-lg">
              <span className="text-xs font-bold text-red-600">
                {displayMode === 'usdt' 
                  ? `-${totalLoss.toFixed(2)}` 
                  : `-${avgLossPercent.toFixed(2)}%`
                }
              </span>
              <span className="text-xs text-gray-500 ml-1">({recentLosses}L)</span>
            </div>
            <div className={`text-center px-2 py-1 rounded-lg ${
              totalPnL > 0 ? 'bg-green-100' : totalPnL < 0 ? 'bg-red-100' : 'bg-gray-100'
            }`}>
              <span className={`text-xs font-bold ${
                totalPnL > 0 ? 'text-green-700' : totalPnL < 0 ? 'text-red-700' : 'text-gray-700'
              }`}>
                {totalPnL >= 0 ? '+' : ''}{totalPnL.toFixed(2)}
              </span>
              <span className="text-xs text-gray-500 ml-1">Net</span>
            </div>
          </div>
        </div>
      </div>

      {/* Bar Chart - Individual trades as bars */}
      <div className="h-56">
        <ResponsiveContainer width="100%" height="100%">
          <BarChart
            data={cumulativeData}
            margin={{ top: 10, right: 10, left: 0, bottom: 0 }}
            barCategoryGap={1}
          >
            <ReferenceLine y={0} stroke="#9ca3af" strokeWidth={1} />
            <XAxis 
              dataKey="index" 
              hide={true}
            />
            <YAxis
              domain={[-maxAbsValue * 1.2, maxAbsValue * 1.2]}
              tickFormatter={(value) => 
                displayMode === 'usdt' 
                  ? `$${value.toFixed(1)}` 
                  : `${value.toFixed(1)}%`
              }
              tick={{ fontSize: 10, fill: '#9ca3af' }}
              axisLine={false}
              tickLine={false}
              width={45}
            />
            <Tooltip content={<CustomTooltip />} cursor={{ fill: 'rgba(0,0,0,0.05)' }} />
            <Bar 
              dataKey={displayMode === 'usdt' ? 'pnl' : 'pnlPercent'}
              maxBarSize={14}
              radius={[3, 3, 3, 3]}
            >
              {cumulativeData.map((entry, index) => (
                <Cell
                  key={`cell-${index}`}
                  fill={entry.status === 'win' ? '#86efac' : '#fca5a5'}
                  stroke={entry.status === 'win' ? '#22c55e' : '#ef4444'}
                  strokeWidth={1}
                />
              ))}
            </Bar>
          </BarChart>
        </ResponsiveContainer>
      </div>

      {/* Max Drawdown & Max Win Streak Stats */}
      <div className="mt-4 grid grid-cols-2 gap-4">
        <div className="flex items-center justify-between p-3 bg-red-50 rounded-lg border border-red-100">
          <div>
            <p className="text-xs text-gray-500">Max Drawdown</p>
            <p className="text-lg font-bold text-red-600">
              -{maxDrawdown.toFixed(2)} USDT
            </p>
          </div>
          <div className="text-2xl">📉</div>
        </div>
        <div className="flex items-center justify-between p-3 bg-green-50 rounded-lg border border-green-100">
          <div>
            <p className="text-xs text-gray-500">Best Win Streak Profit</p>
            <p className="text-lg font-bold text-green-600">
              +{maxWinStreakProfit.toFixed(2)} USDT
            </p>
          </div>
          <div className="text-2xl">🔥</div>
        </div>
      </div>

      {/* Visual streak indicator */}
      <div className="mt-4 flex items-center gap-1 overflow-x-auto pb-2">
        <span className="text-xs text-gray-400 mr-2 flex-shrink-0">Recent:</span>
        {displayData.slice(-20).map((trade, index) => (
          <div
            key={index}
            className={`w-3 h-3 rounded-sm flex-shrink-0 ${
              trade.status === 'win' ? 'bg-green-400' : 'bg-red-400'
            }`}
            title={`${trade.symbol} - ${trade.status} (${trade.pnl >= 0 ? '+' : ''}${trade.pnl.toFixed(2)} / ${trade.pnlPercent >= 0 ? '+' : ''}${trade.pnlPercent.toFixed(2)}%)`}
          />
        ))}
      </div>
    </div>
  );
}

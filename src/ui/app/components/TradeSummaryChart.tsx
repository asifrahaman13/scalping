'use client';

import { PieChart, Pie, Cell, ResponsiveContainer, Legend, Tooltip } from 'recharts';

interface TradeSummaryChartProps {
  totalTrades: number;
  wins: number;
  losses: number;
  openPositions: number;
}

const COLORS = {
  win: '#10B981',    // Green for wins
  loss: '#EF4444',   // Red for losses
  open: '#6B7280',   // Gray for open positions
};

export default function TradeSummaryChart({
  totalTrades,
  wins,
  losses,
  openPositions
}: TradeSummaryChartProps) {
  // Prepare data for the pie chart
  const data = [
    {
      name: 'Wins',
      value: wins,
      color: COLORS.win,
      percentage: totalTrades > 0 ? ((wins / totalTrades) * 100).toFixed(1) : '0'
    },
    {
      name: 'Losses',
      value: losses,
      color: COLORS.loss,
      percentage: totalTrades > 0 ? ((losses / totalTrades) * 100).toFixed(1) : '0'
    },
    {
      name: 'Open',
      value: openPositions,
      color: COLORS.open,
      percentage: totalTrades > 0 ? ((openPositions / totalTrades) * 100).toFixed(1) : '0'
    }
  ].filter(item => item.value > 0); // Only show categories with values

  const CustomTooltip = ({ active, payload }: any) => {
    if (active && payload && payload.length) {
      const data = payload[0].payload;
      return (
        <div className="bg-white border border-gray-200 rounded-lg shadow-lg p-3">
          <p className="text-sm font-medium text-gray-900">{data.name}</p>
          <p className="text-sm text-gray-600">
            {data.value} trades ({data.percentage}%)
          </p>
        </div>
      );
    }
    return null;
  };

  const CustomLegend = ({ payload }: any) => {
    return (
      <div className="flex justify-center space-x-6 mt-4">
        {payload.map((entry: any, index: number) => (
          <div key={index} className="flex items-center space-x-2">
            <div
              className="w-3 h-3 rounded-full"
              style={{ backgroundColor: entry.color }}
            />
            <span className="text-sm text-gray-600">
              {entry.value}: {entry.payload.value} ({entry.payload.percentage}%)
            </span>
          </div>
        ))}
      </div>
    );
  };

  if (totalTrades === 0) {
    return (
      <div className="bg-white rounded-lg shadow-sm border border-gray-200 p-6">
        <h3 className="text-lg font-semibold text-gray-900 mb-4">Trade Summary</h3>
        <div className="flex items-center justify-center h-64">
          <div className="text-center">
            <div className="text-gray-400 text-4xl mb-2">📊</div>
            <div className="text-gray-500 text-sm">No trades to display</div>
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="bg-white rounded-lg shadow-sm border border-gray-200 p-6">
      <h3 className="text-lg font-semibold text-gray-900 mb-4">Trade Summary</h3>
      <div className="h-64">
        <ResponsiveContainer width="100%" height="100%">
          <PieChart>
            <Pie
              data={data}
              cx="50%"
              cy="50%"
              innerRadius={40}
              outerRadius={80}
              paddingAngle={2}
              dataKey="value"
            >
              {data.map((entry, index) => (
                <Cell key={`cell-${index}`} fill={entry.color} />
              ))}
            </Pie>
            <Tooltip content={<CustomTooltip />} />
            <Legend content={<CustomLegend />} />
          </PieChart>
        </ResponsiveContainer>
      </div>

      {/* Summary Stats */}
      <div className="mt-6 grid grid-cols-2 md:grid-cols-4 gap-4">
        <div className="text-center">
          <div className="text-2xl font-bold text-blue-600">{totalTrades}</div>
          <div className="text-xs text-gray-500">Total Trades</div>
        </div>
        <div className="text-center">
          <div className="text-2xl font-bold text-green-600">{wins}</div>
          <div className="text-xs text-gray-500">Wins</div>
        </div>
        <div className="text-center">
          <div className="text-2xl font-bold text-red-600">{losses}</div>
          <div className="text-xs text-gray-500">Losses</div>
        </div>
        <div className="text-center">
          <div className="text-2xl font-bold text-gray-600">{openPositions}</div>
          <div className="text-xs text-gray-500">Open</div>
        </div>
      </div>

      {/* Win Rate & Performance */}
      {wins + losses > 0 && (
        <div className="mt-4 grid grid-cols-2 gap-4 text-center">
          <div>
            <div className="text-sm text-gray-600">Win Rate</div>
            <div className="text-lg font-bold text-green-600">
              {((wins / (wins + losses)) * 100).toFixed(1)}%
            </div>
          </div>
          <div>
            <div className="text-sm text-gray-600">Profit Factor</div>
            <div className="text-lg font-bold text-blue-600">
              {losses > 0 ? (wins / losses).toFixed(2) : wins > 0 ? '∞' : '0.00'}
            </div>
          </div>
        </div>
      )}

      {/* Trading Insights */}
      {totalTrades > 0 && (
        <div className="mt-4 p-3 bg-gray-50 rounded-lg">
          <div className="text-xs text-gray-600 text-center">
            {wins > losses ? (
              <span className="text-green-600 font-medium">
                📈 Strong performance - keep up the good work!
              </span>
            ) : losses > wins ? (
              <span className="text-red-600 font-medium">
                📉 Room for improvement - review your strategy
              </span>
            ) : (
              <span className="text-blue-600 font-medium">
                ⚖️ Balanced results - analyze what works
              </span>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
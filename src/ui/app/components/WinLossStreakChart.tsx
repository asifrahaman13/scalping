'use client';

import {
  BarChart,
  Bar,
  XAxis,
  YAxis,
  CartesianGrid,
  Tooltip,
  ResponsiveContainer,
  Cell,
  ReferenceLine,
} from 'recharts';

interface Trade {
  _id: string;
  timestamp: string;
  position_status?: string;
}

interface WinLossStreakChartProps {
  trades: Trade[];
}

const IST = 'Asia/Kolkata';

/** YYYY-MM-DD for the trade's date in IST (so "Jan 28" matches the bucket). */
function getISTDateKey(timestamp: string): string {
  return new Date(timestamp).toLocaleDateString('en-CA', { timeZone: IST });
}

/** Display label for the trade's date in IST (e.g. "Jan 28"). */
function getISTDisplayDate(timestamp: string): string {
  return new Date(timestamp).toLocaleDateString('en-US', {
    timeZone: IST,
    month: 'short',
    day: 'numeric',
  });
}

interface DayData {
  date: string;
  displayDate: string;
  wins: number;
  losses: number;
  net: number;
  total: number;
}

export default function WinLossStreakChart({ trades }: WinLossStreakChartProps) {
  // Filter to only closed trades (win or loss)
  const closedTrades = trades.filter(
    (t) => t.position_status === 'win' || t.position_status === 'loss'
  );

  // Group trades by IST day so "Jan 28" shows trades that happened on 28th in India
  const groupedByDay = closedTrades.reduce((acc: Record<string, DayData>, trade) => {
    const dateKey = getISTDateKey(trade.timestamp);
    const displayDate = getISTDisplayDate(trade.timestamp);

    if (!acc[dateKey]) {
      acc[dateKey] = {
        date: dateKey,
        displayDate,
        wins: 0,
        losses: 0,
        net: 0,
        total: 0,
      };
    }

    if (trade.position_status === 'win') {
      acc[dateKey].wins += 1;
      acc[dateKey].net += 1;
    } else if (trade.position_status === 'loss') {
      acc[dateKey].losses += 1;
      acc[dateKey].net -= 1;
    }
    acc[dateKey].total += 1;

    return acc;
  }, {});

  // Convert to array and sort by date
  const dailyData = Object.values(groupedByDay).sort(
    (a, b) => new Date(a.date).getTime() - new Date(b.date).getTime()
  );

  // Calculate streaks
  const calculateStreaks = () => {
    let currentStreak = 0;
    let maxWinStreak = 0;
    let maxLossStreak = 0;
    let currentWinStreak = 0;
    let currentLossStreak = 0;

    // Sort trades by timestamp
    const sortedTrades = [...closedTrades].sort(
      (a, b) => new Date(a.timestamp).getTime() - new Date(b.timestamp).getTime()
    );

    for (const trade of sortedTrades) {
      if (trade.position_status === 'win') {
        currentWinStreak += 1;
        currentLossStreak = 0;
        maxWinStreak = Math.max(maxWinStreak, currentWinStreak);
      } else {
        currentLossStreak += 1;
        currentWinStreak = 0;
        maxLossStreak = Math.max(maxLossStreak, currentLossStreak);
      }
    }

    // Current streak (most recent)
    if (sortedTrades.length > 0) {
      const lastTrade = sortedTrades[sortedTrades.length - 1];
      currentStreak = lastTrade.position_status === 'win' ? currentWinStreak : -currentLossStreak;
    }

    return { currentStreak, maxWinStreak, maxLossStreak };
  };

  const streaks = calculateStreaks();

  const CustomTooltip = ({ active, payload, label }: any) => {
    if (active && payload && payload.length) {
      const data = payload[0].payload;
      return (
        <div className="bg-white border border-gray-200 rounded-lg shadow-lg p-4">
          <p className="text-sm font-semibold text-gray-900 mb-2">{data.displayDate}</p>
          <div className="space-y-1">
            <p className="text-sm">
              <span className="inline-block w-3 h-3 rounded-full bg-green-400 mr-2"></span>
              Wins: <span className="font-medium text-green-600">{data.wins}</span>
            </p>
            <p className="text-sm">
              <span className="inline-block w-3 h-3 rounded-full bg-red-400 mr-2"></span>
              Losses: <span className="font-medium text-red-600">{data.losses}</span>
            </p>
            <p className="text-sm text-gray-600 border-t pt-1 mt-1">
              Net: <span className={`font-medium ${data.net >= 0 ? 'text-green-600' : 'text-red-600'}`}>
                {data.net >= 0 ? '+' : ''}{data.net}
              </span>
            </p>
          </div>
        </div>
      );
    }
    return null;
  };

  if (closedTrades.length === 0) {
    return (
      <div className="bg-white rounded-lg shadow-sm border border-gray-200 p-6">
        <h3 className="text-lg font-semibold text-gray-900 mb-4">Win/Loss Performance</h3>
        <div className="flex items-center justify-center h-64">
          <div className="text-center">
            <div className="text-gray-400 text-4xl mb-2">📊</div>
            <div className="text-gray-500 text-sm">No closed trades to display</div>
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="bg-white rounded-lg shadow-sm border border-gray-200 p-6">
      <div className="flex items-center justify-between mb-4">
        <h3 className="text-lg font-semibold text-gray-900">Win/Loss Performance</h3>
        <div className="flex items-center gap-4 text-xs">
          <div className="flex items-center gap-1">
            <div className="w-3 h-3 rounded-sm bg-green-400"></div>
            <span className="text-gray-600">Wins</span>
          </div>
          <div className="flex items-center gap-1">
            <div className="w-3 h-3 rounded-sm bg-red-400"></div>
            <span className="text-gray-600">Losses</span>
          </div>
        </div>
      </div>

      {/* Bar Chart */}
      <div className="h-64">
        <ResponsiveContainer width="100%" height="100%">
          <BarChart
            data={dailyData}
            margin={{ top: 20, right: 30, left: 0, bottom: 5 }}
          >
            <CartesianGrid strokeDasharray="3 3" stroke="#f0f0f0" />
            <XAxis
              dataKey="displayDate"
              tick={{ fontSize: 11, fill: '#6b7280' }}
              tickLine={false}
              axisLine={{ stroke: '#e5e7eb' }}
            />
            <YAxis
              tick={{ fontSize: 11, fill: '#6b7280' }}
              tickLine={false}
              axisLine={{ stroke: '#e5e7eb' }}
              allowDecimals={false}
            />
            <Tooltip content={<CustomTooltip />} />
            <ReferenceLine y={0} stroke="#9ca3af" strokeDasharray="3 3" />
            <Bar
              dataKey="wins"
              name="Wins"
              fill="#86efac"
              radius={[4, 4, 0, 0]}
              maxBarSize={40}
            />
            <Bar
              dataKey="losses"
              name="Losses"
              fill="#fca5a5"
              radius={[4, 4, 0, 0]}
              maxBarSize={40}
            />
          </BarChart>
        </ResponsiveContainer>
      </div>

      {/* Streak Stats */}
      <div className="mt-6 grid grid-cols-3 gap-4">
        <div className="text-center p-3 bg-gray-50 rounded-lg">
          <div className={`text-2xl font-bold ${
            streaks.currentStreak > 0 ? 'text-green-600' : 
            streaks.currentStreak < 0 ? 'text-red-600' : 'text-gray-600'
          }`}>
            {streaks.currentStreak > 0 ? `+${streaks.currentStreak}` : streaks.currentStreak}
          </div>
          <div className="text-xs text-gray-500 mt-1">Current Streak</div>
        </div>
        <div className="text-center p-3 bg-green-50 rounded-lg">
          <div className="text-2xl font-bold text-green-600">
            {streaks.maxWinStreak}
          </div>
          <div className="text-xs text-gray-500 mt-1">Best Win Streak</div>
        </div>
        <div className="text-center p-3 bg-red-50 rounded-lg">
          <div className="text-2xl font-bold text-red-600">
            {streaks.maxLossStreak}
          </div>
          <div className="text-xs text-gray-500 mt-1">Worst Loss Streak</div>
        </div>
      </div>

      {/* Daily Performance Summary */}
      {dailyData.length > 0 && (
        <div className="mt-4 p-3 bg-gray-50 rounded-lg">
          <div className="text-xs text-gray-600 text-center">
            {dailyData.length === 1 ? (
              <span>Trading data for {dailyData[0].displayDate}</span>
            ) : (
              <span>
                Showing {dailyData.length} trading days from {dailyData[0].displayDate} to {dailyData[dailyData.length - 1].displayDate}
              </span>
            )}
          </div>
        </div>
      )}
    </div>
  );
}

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
} from 'recharts';

interface Trade {
  _id: string;
  timestamp: string;
  position_status?: string;
}

interface SessionWinRateChartProps {
  trades: Trade[];
}

// UTC session ranges (hours, inclusive start, exclusive end)
// Classification uses UTC; display uses IST (UTC+5:30) for readability.
// Asia: 00:00–09:00 UTC → 05:30–14:30 IST (5:30 am – 2:30 pm IST)
// London: 07:00–16:00 UTC → 12:30–21:30 IST (12:30 pm – 9:30 pm IST)
// NY: 12:00–21:00 UTC → 17:30–02:30 IST (5:30 pm – 2:30 am IST)
// Others: 21:00–24:00 UTC (remaining) → 2:30 am – 6:30 am IST
const SESSIONS = [
  { id: 'asia', name: 'Asia', label: 'Asia', utcRange: '00:00–09:00 UTC', istRange: '5:30 am – 2:30 pm IST', emoji: '🌏', hourStart: 0, hourEnd: 9, color: '#93c5fd' },
  { id: 'london', name: 'London', label: 'London', utcRange: '07:00–16:00 UTC', istRange: '12:30 pm – 9:30 pm IST', emoji: '🇬🇧', hourStart: 7, hourEnd: 16, color: '#fcd34d' },
  { id: 'ny', name: 'NY', label: 'NY', utcRange: '12:00–21:00 UTC', istRange: '5:30 pm – 2:30 am IST', emoji: '🇺🇸', hourStart: 12, hourEnd: 21, color: '#86efac' },
  { id: 'others', name: 'Others (remaining times)', label: 'Others (remaining)', utcRange: '21:00–24:00 UTC', istRange: '2:30 am – 6:30 am IST', emoji: '🕐', hourStart: 21, hourEnd: 24, color: '#d1d5db' },
] as const;

function getUTCHour(timestamp: string): number {
  const date = new Date(timestamp);
  return date.getUTCHours();
}

function inSession(hour: number, start: number, end: number): boolean {
  return hour >= start && hour < end;
}

export default function SessionWinRateChart({ trades }: SessionWinRateChartProps) {
  const closedTrades = trades.filter(
    (t) => t.position_status === 'win' || t.position_status === 'loss'
  );

  const sessionData = SESSIONS.map((session) => {
    const inRange = closedTrades.filter((t) => {
      const h = getUTCHour(t.timestamp);
      return inSession(h, session.hourStart, session.hourEnd);
    });
    const wins = inRange.filter((t) => t.position_status === 'win').length;
    const total = inRange.length;
    const winRatePct = total > 0 ? Math.round((wins / total) * 1000) / 10 : 0;
    return {
      ...session,
      wins,
      losses: total - wins,
      total,
      winRatePct,
      displayLabel: `${session.emoji} ${session.label}`,
    };
  });

  const CustomTooltip = ({ active, payload }: { active?: boolean; payload?: Array<{ payload: typeof sessionData[0] }> }) => {
    if (!active || !payload?.length) return null;
    const d = payload[0].payload;
    return (
      <div className="bg-white border border-gray-200 rounded-lg shadow-lg p-4 min-w-[200px]">
        <p className="text-sm font-semibold text-gray-900 mb-1">
          {d.id === 'others' ? `${d.emoji} ${d.name}` : `${d.emoji} ${d.name} Session`}
        </p>
        <p className="text-xs font-medium text-gray-700 mb-0.5">{d.istRange}</p>
        <p className="text-xs text-gray-400 mb-2">({d.utcRange})</p>
        <div className="space-y-1 text-sm">
          <p>
            <span className="inline-block w-2 h-2 rounded-full bg-green-400 mr-2"></span>
            Wins: <span className="font-medium text-green-600">{d.wins}</span>
          </p>
          <p>
            <span className="inline-block w-2 h-2 rounded-full bg-red-400 mr-2"></span>
            Losses: <span className="font-medium text-red-600">{d.losses}</span>
          </p>
          <p className="text-gray-600">Total: {d.total}</p>
          <p className="pt-1 border-t border-gray-100 font-medium">
            Win rate: <span className="text-blue-600">{d.winRatePct}%</span>
          </p>
        </div>
      </div>
    );
  };

  if (closedTrades.length === 0) {
    return (
      <div className="bg-white rounded-lg shadow-sm border border-gray-200 p-6">
        <h3 className="text-lg font-semibold text-gray-900 mb-4">Win Rate by Trading Session (IST)</h3>
        <div className="flex items-center justify-center h-64">
          <div className="text-center">
            <div className="text-gray-400 text-4xl mb-2">🌐</div>
            <div className="text-gray-500 text-sm">No closed trades to display</div>
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="bg-white rounded-lg shadow-sm border border-gray-200 p-6">
      <div className="mb-4">
        <h3 className="text-lg font-semibold text-gray-900">Win Rate by Trading Session</h3>
        <p className="text-xs text-gray-600 mt-0.5">
          Asia 5:30 am – 2:30 pm IST · London 12:30 pm – 9:30 pm IST · NY 5:30 pm – 2:30 am IST · Others 2:30 am – 6:30 am IST
        </p>
        <p className="text-xs text-gray-400 mt-0.5">
          (Times in Indian Standard Time. Trades are classified by UTC session.)
        </p>
      </div>

      <div className="h-64">
        <ResponsiveContainer width="100%" height="100%">
          <BarChart
            data={sessionData}
            margin={{ top: 28, right: 24, left: 24, bottom: 8 }}
          >
            <CartesianGrid strokeDasharray="3 3" stroke="#f0f0f0" />
            <XAxis
              type="category"
              dataKey="displayLabel"
              tick={{ fontSize: 11, fill: '#6b7280' }}
              tickLine={false}
              axisLine={{ stroke: '#e5e7eb' }}
            />
            <YAxis
              type="number"
              domain={[0, 100]}
              tick={{ fontSize: 11, fill: '#6b7280' }}
              tickLine={false}
              axisLine={{ stroke: '#e5e7eb' }}
              tickFormatter={(v) => `${v}%`}
            />
            <Tooltip content={<CustomTooltip />} />
            <Bar
              dataKey="winRatePct"
              name="Win rate"
              radius={[4, 4, 0, 0]}
              maxBarSize={48}
              label={{ position: 'top', formatter: (v: unknown) => `${Number(v ?? 0)}%`, fontSize: 11, fill: '#374151' }}
            >
              {sessionData.map((entry, index) => (
                <Cell key={entry.id} fill={entry.color} />
              ))}
            </Bar>
          </BarChart>
        </ResponsiveContainer>
      </div>

      <div className="mt-4 flex flex-wrap gap-4 justify-center text-xs text-gray-600">
        {sessionData.map((s) => (
          <span key={s.id} title={s.istRange} className="cursor-help">
            <span className="font-medium">{s.emoji} {s.label}:</span> {s.winRatePct}% ({s.wins}W / {s.losses}L)
          </span>
        ))}
      </div>
      {sessionData.find((s) => s.id === 'others')?.total === 0 && (
        <p className="mt-3 text-xs text-gray-500 text-center">
          Others = 2:30–6:30 am IST. No trades in this window yet — that&apos;s normal (late night / early morning).
        </p>
      )}
    </div>
  );
}

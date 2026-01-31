'use client';

import { useState, useEffect } from 'react';

interface DirectionData {
  symbol: string;
  direction: string;
  timestamp: string;
  timeframe: string;
  candles_analyzed: number;
  filtered_highs: Array<{ index: number; price: number }>;
  filtered_lows: Array<{ index: number; price: number }>;
  manual_override?: boolean;
  override_timestamp?: string;
}

export default function DirectionsPage() {
  const [directions, setDirections] = useState<DirectionData[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [editingSymbol, setEditingSymbol] = useState<string | null>(null);
  const [saving, setSaving] = useState<string | null>(null);

  const fetchDirections = async () => {
    try {
      setLoading(true);
      const response = await fetch('/api/directions');
      if (!response.ok) {
        throw new Error('Failed to fetch directions');
      }
      const data = await response.json();
      setDirections(data.directions || []);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Unknown error');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    fetchDirections();
    // Auto-refresh every 30 seconds
    const interval = setInterval(fetchDirections, 30000);
    return () => clearInterval(interval);
  }, []);

  const updateDirection = async (symbol: string, newDirection: string) => {
    try {
      setSaving(symbol);
      const response = await fetch(`/api/directions/${symbol}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ direction: newDirection }),
      });
      
      if (!response.ok) {
        throw new Error('Failed to update direction');
      }
      
      // Refresh the list
      await fetchDirections();
      setEditingSymbol(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to update');
    } finally {
      setSaving(null);
    }
  };

  const getDirectionColor = (direction: string) => {
    switch (direction.toLowerCase()) {
      case 'bullish':
        return 'text-emerald-400 bg-emerald-500/10 border-emerald-500/30';
      case 'bearish':
        return 'text-red-400 bg-red-500/10 border-red-500/30';
      case 'ranged':
        return 'text-amber-400 bg-amber-500/10 border-amber-500/30';
      default:
        return 'text-slate-400 bg-slate-500/10 border-slate-500/30';
    }
  };

  const getDirectionIcon = (direction: string) => {
    switch (direction.toLowerCase()) {
      case 'bullish':
        return '↑';
      case 'bearish':
        return '↓';
      case 'ranged':
        return '↔';
      default:
        return '?';
    }
  };

  const formatTimestamp = (timestamp: string) => {
    try {
      const date = new Date(timestamp);
      return date.toLocaleString();
    } catch {
      return timestamp;
    }
  };

  const getTimeSince = (timestamp: string) => {
    try {
      const date = new Date(timestamp);
      const now = new Date();
      const diffMs = now.getTime() - date.getTime();
      const diffMins = Math.floor(diffMs / 60000);
      const diffHours = Math.floor(diffMins / 60);
      const diffDays = Math.floor(diffHours / 24);
      
      if (diffDays > 0) return `${diffDays}d ago`;
      if (diffHours > 0) return `${diffHours}h ago`;
      if (diffMins > 0) return `${diffMins}m ago`;
      return 'just now';
    } catch {
      return '';
    }
  };

  // Count by direction
  const bullishCount = directions.filter(d => d.direction === 'bullish').length;
  const bearishCount = directions.filter(d => d.direction === 'bearish').length;
  const rangedCount = directions.filter(d => d.direction === 'ranged').length;

  return (
    <div className="min-h-screen bg-slate-950">
      {/* Gradient background effect */}
      <div className="fixed inset-0 bg-gradient-to-br from-blue-600/5 via-transparent to-purple-600/5 pointer-events-none" />
      
      <div className="relative w-full px-6 py-6">
        {/* Header */}
        <div className="mb-8">
          <h1 className="text-3xl font-bold bg-gradient-to-r from-white to-slate-400 bg-clip-text text-transparent mb-2">
            Market Directions
          </h1>
          <p className="text-slate-500">View and override market direction for each symbol (from Service A)</p>
        </div>

        {/* Summary Stats */}
        <div className="grid grid-cols-1 md:grid-cols-4 gap-4 mb-8">
          <div className="bg-slate-900/50 border border-slate-800 rounded-xl p-4">
            <div className="text-slate-400 text-sm mb-1">Total Symbols</div>
            <div className="text-2xl font-bold text-white">{directions.length}</div>
          </div>
          <div className="bg-slate-900/50 border border-emerald-800/30 rounded-xl p-4">
            <div className="text-emerald-400 text-sm mb-1">Bullish ↑</div>
            <div className="text-2xl font-bold text-emerald-400">{bullishCount}</div>
          </div>
          <div className="bg-slate-900/50 border border-red-800/30 rounded-xl p-4">
            <div className="text-red-400 text-sm mb-1">Bearish ↓</div>
            <div className="text-2xl font-bold text-red-400">{bearishCount}</div>
          </div>
          <div className="bg-slate-900/50 border border-amber-800/30 rounded-xl p-4">
            <div className="text-amber-400 text-sm mb-1">Ranged ↔</div>
            <div className="text-2xl font-bold text-amber-400">{rangedCount}</div>
          </div>
        </div>

        {/* Refresh Button */}
        <div className="mb-4 flex justify-between items-center">
          <button
            onClick={fetchDirections}
            disabled={loading}
            className="px-4 py-2 bg-blue-600 hover:bg-blue-700 disabled:bg-slate-700 text-white rounded-lg text-sm font-medium transition-colors cursor-pointer disabled:cursor-not-allowed"
          >
            {loading ? 'Loading...' : 'Refresh'}
          </button>
          <span className="text-slate-500 text-sm">Auto-refreshes every 30s</span>
        </div>

        {/* Error Message */}
        {error && (
          <div className="mb-4 p-4 bg-red-500/10 border border-red-500/30 rounded-xl text-red-400">
            {error}
          </div>
        )}

        {/* Directions Table */}
        <div className="bg-slate-900/50 border border-slate-800 rounded-xl overflow-hidden">
          <div className="overflow-x-auto">
            <table className="w-full">
              <thead>
                <tr className="border-b border-slate-800">
                  <th className="text-left px-4 py-3 text-slate-400 font-medium text-sm">Symbol</th>
                  <th className="text-left px-4 py-3 text-slate-400 font-medium text-sm">Direction</th>
                  <th className="text-left px-4 py-3 text-slate-400 font-medium text-sm">Timeframe</th>
                  <th className="text-left px-4 py-3 text-slate-400 font-medium text-sm">Swings (H/L)</th>
                  <th className="text-left px-4 py-3 text-slate-400 font-medium text-sm">Last Updated</th>
                  <th className="text-left px-4 py-3 text-slate-400 font-medium text-sm">Source</th>
                  <th className="text-left px-4 py-3 text-slate-400 font-medium text-sm">Actions</th>
                </tr>
              </thead>
              <tbody>
                {loading && directions.length === 0 ? (
                  <tr>
                    <td colSpan={7} className="px-4 py-8 text-center text-slate-500">
                      Loading directions...
                    </td>
                  </tr>
                ) : directions.length === 0 ? (
                  <tr>
                    <td colSpan={7} className="px-4 py-8 text-center text-slate-500">
                      No directions found. Make sure Service A is running and has analyzed symbols.
                    </td>
                  </tr>
                ) : (
                  directions.map((item) => (
                    <tr key={item.symbol} className="border-b border-slate-800/50 hover:bg-slate-800/30 transition-colors">
                      <td className="px-4 py-3">
                        <span className="font-mono text-white font-medium">{item.symbol}</span>
                      </td>
                      <td className="px-4 py-3">
                        {editingSymbol === item.symbol ? (
                          <div className="flex gap-2">
                            {['bullish', 'bearish', 'ranged'].map((dir) => (
                              <button
                                key={dir}
                                onClick={() => updateDirection(item.symbol, dir)}
                                disabled={saving === item.symbol}
                                className={`px-3 py-1 rounded-lg text-xs font-medium border transition-colors cursor-pointer disabled:cursor-not-allowed ${
                                  item.direction === dir
                                    ? getDirectionColor(dir)
                                    : 'text-slate-400 border-slate-700 hover:border-slate-500'
                                } ${saving === item.symbol ? 'opacity-50' : ''}`}
                              >
                                {getDirectionIcon(dir)} {dir}
                              </button>
                            ))}
                            <button
                              onClick={() => setEditingSymbol(null)}
                              className="px-2 py-1 text-slate-400 hover:text-white text-xs cursor-pointer"
                            >
                              ✕
                            </button>
                          </div>
                        ) : (
                          <span className={`inline-flex items-center gap-1 px-3 py-1 rounded-lg text-sm font-medium border ${getDirectionColor(item.direction)}`}>
                            {getDirectionIcon(item.direction)} {item.direction}
                          </span>
                        )}
                      </td>
                      <td className="px-4 py-3 text-slate-400">{item.timeframe}</td>
                      <td className="px-4 py-3 text-slate-400">
                        <span className="text-emerald-400">{item.filtered_highs?.length || 0}H</span>
                        {' / '}
                        <span className="text-red-400">{item.filtered_lows?.length || 0}L</span>
                      </td>
                      <td className="px-4 py-3">
                        <div className="text-slate-400 text-sm">{getTimeSince(item.timestamp)}</div>
                        <div className="text-slate-600 text-xs">{formatTimestamp(item.timestamp)}</div>
                      </td>
                      <td className="px-4 py-3">
                        {item.manual_override ? (
                          <span className="text-amber-400 text-xs">Manual Override</span>
                        ) : (
                          <span className="text-slate-500 text-xs">Service A</span>
                        )}
                      </td>
                      <td className="px-4 py-3">
                        <button
                          onClick={() => setEditingSymbol(editingSymbol === item.symbol ? null : item.symbol)}
                          className="px-3 py-1 text-blue-400 hover:text-blue-300 text-sm font-medium cursor-pointer"
                        >
                          {editingSymbol === item.symbol ? 'Cancel' : 'Edit'}
                        </button>
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </div>

        {/* Legend */}
        <div className="mt-6 text-slate-500 text-sm">
          <p><strong>Note:</strong> Manual overrides will be replaced by Service A on its next analysis cycle unless you disable the symbol in Service A.</p>
        </div>
      </div>
    </div>
  );
}

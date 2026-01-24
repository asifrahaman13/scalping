'use client';

import { useState, useEffect } from 'react';
import TradeSummaryChart from '../components/TradeSummaryChart';
import BalanceDisplay from '../components/BalanceDisplay';

interface TradeRecord {
  _id: string;
  position_status?: string;
}

export default function AnalyticsPage() {
  const [trades, setTrades] = useState<TradeRecord[]>([]);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    fetchTrades();
  }, []);

  const fetchTrades = async () => {
    try {
      setLoading(true);
      const response = await fetch('/api/trades?limit=1000'); // Get all trades for analytics
      if (response.ok) {
        const data = await response.json();
        setTrades(data.trades || []);
      }
    } catch (error) {
      console.error('Error fetching trades:', error);
    } finally {
      setLoading(false);
    }
  };

  const analytics = {
    totalTrades: trades.length,
    wins: trades.filter(t => t.position_status === 'win').length,
    losses: trades.filter(t => t.position_status === 'loss').length,
    openPositions: trades.filter(t => t.position_status === 'open' || !t.position_status).length
  };

  if (loading) {
    return (
      <div className="min-h-screen bg-gray-50">
        <div className="max-w-7xl mx-auto p-6">
          <div className="flex items-center justify-center min-h-[400px]">
            <div className="animate-spin rounded-full h-12 w-12 border-b-2 border-blue-500"></div>
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="min-h-screen bg-gray-50">
      <div className="max-w-7xl mx-auto p-6">
        {/* Header */}
        <div className="mb-8">
          <h1 className="text-3xl font-bold text-gray-900 mb-2">Trading Analytics</h1>
          <p className="text-gray-600">Performance overview and balance summary</p>
        </div>

        {/* Analytics Content */}
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
          <TradeSummaryChart
            totalTrades={analytics.totalTrades}
            wins={analytics.wins}
            losses={analytics.losses}
            openPositions={analytics.openPositions}
          />
          <BalanceDisplay />
        </div>
      </div>
    </div>
  );
}
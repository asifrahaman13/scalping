'use client';

import { useState, useEffect } from 'react';
import TradeSummaryChart from '../components/TradeSummaryChart';
import BalanceDisplay from '../components/BalanceDisplay';
import WinLossStreakChart from '../components/WinLossStreakChart';
import TradeSequenceChart from '../components/TradeSequenceChart';
import SessionWinRateChart from '../components/SessionWinRateChart';

interface TradeRecord {
  _id: string;
  timestamp: string;
  symbol?: string;
  direction?: string;
  pattern_type?: string;  // "swing_point" | "displacement" | "breakout_candle"
  entry_price?: number;
  stop_loss_price?: number;
  take_profit_price?: number;
  quantity?: number;
  trade_value_usdt?: number;
  position_status?: string;
}

interface SyncResult {
  success: boolean;
  message?: string;
  result?: {
    synced: number;
    wins: number;
    losses: number;
  };
}

export default function AnalyticsPage() {
  const [trades, setTrades] = useState<TradeRecord[]>([]);
  const [loading, setLoading] = useState(true);
  const [syncing, setSyncing] = useState(false);
  const [syncMessage, setSyncMessage] = useState<string | null>(null);

  useEffect(() => {
    syncAndFetchTrades();
  }, []);

  const syncTrades = async (): Promise<SyncResult | null> => {
    try {
      setSyncing(true);
      setSyncMessage('Syncing trades from CoinDCX...');
      
      const response = await fetch('/api/trades/sync', {
        method: 'POST',
      });
      
      if (response.ok) {
        const data: SyncResult = await response.json();
        if (data.success && data.result && data.result.synced > 0) {
          setSyncMessage(`Synced ${data.result.synced} trades (${data.result.wins} wins, ${data.result.losses} losses)`);
        } else {
          setSyncMessage(null);
        }
        return data;
      } else {
        const errorData = await response.json();
        console.error('Sync error:', errorData);
        setSyncMessage(null);
        return null;
      }
    } catch (error) {
      console.error('Error syncing trades:', error);
      setSyncMessage(null);
      return null;
    } finally {
      setSyncing(false);
    }
  };

  const fetchTrades = async () => {
    try {
      const response = await fetch('/api/trades?limit=1000');
      if (response.ok) {
        const data = await response.json();
        setTrades(data.trades || []);
      }
    } catch (error) {
      console.error('Error fetching trades:', error);
    }
  };

  const syncAndFetchTrades = async () => {
    try {
      setLoading(true);
      // First sync trades from CoinDCX
      await syncTrades();
      // Then fetch updated trades
      await fetchTrades();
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

  const handleManualSync = async () => {
    await syncAndFetchTrades();
  };

  return (
    <div className="min-h-screen bg-gray-50">
      <div className="max-w-7xl mx-auto p-6">
        {/* Header */}
        <div className="mb-8 flex items-center justify-between">
          <div>
            <h1 className="text-3xl font-bold text-gray-900 mb-2">Trading Analytics</h1>
            <p className="text-gray-600">Performance overview and balance summary</p>
          </div>
          <div className="flex items-center gap-4">
            {syncMessage && (
              <span className="text-sm text-green-600 bg-green-50 px-3 py-1 rounded-full">
                {syncMessage}
              </span>
            )}
            <button
              onClick={handleManualSync}
              disabled={syncing || loading}
              className={`flex items-center gap-2 px-4 py-2 rounded-lg font-medium transition-colors ${
                syncing || loading
                  ? 'bg-gray-100 text-gray-400 cursor-not-allowed'
                  : 'bg-blue-500 text-white hover:bg-blue-600 cursor-pointer'
              }`}
            >
              {syncing ? (
                <>
                  <svg className="animate-spin h-4 w-4" viewBox="0 0 24 24">
                    <circle
                      className="opacity-25"
                      cx="12"
                      cy="12"
                      r="10"
                      stroke="currentColor"
                      strokeWidth="4"
                      fill="none"
                    />
                    <path
                      className="opacity-75"
                      fill="currentColor"
                      d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z"
                    />
                  </svg>
                  Syncing...
                </>
              ) : (
                <>
                  <svg className="h-4 w-4" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                    <path
                      strokeLinecap="round"
                      strokeLinejoin="round"
                      strokeWidth={2}
                      d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15"
                    />
                  </svg>
                  Sync from CoinDCX
                </>
              )}
            </button>
          </div>
        </div>

        {/* Trade Sequence Chart - Individual trades as bars (TOP) */}
        <div className="mb-6">
          <TradeSequenceChart trades={trades} />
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

        {/* Win/Loss by Day Chart - Full Width */}
        <div className="mt-6">
          <WinLossStreakChart trades={trades} />
        </div>

        {/* Win Rate by Trading Session (Asia / London / NY UTC) - Full Width */}
        <div className="mt-6">
          <SessionWinRateChart trades={trades} />
        </div>
      </div>
    </div>
  );
}
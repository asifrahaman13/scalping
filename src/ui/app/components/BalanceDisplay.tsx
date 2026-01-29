'use client';

import { useState, useEffect } from 'react';

interface BalanceData {
  id: string;
  currency: string;
  balance: number;
  locked_balance: number;
  available_balance: number;
  cross_order_margin: number;
  cross_user_margin: number;
}

interface BalanceResponse {
  success: boolean;
  balance: BalanceData;
  timestamp: string;
}

export default function BalanceDisplay() {
  const [balance, setBalance] = useState<BalanceData | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [lastUpdated, setLastUpdated] = useState<Date | null>(null);

  const fetchBalance = async () => {
    try {
      setLoading(true);
      setError(null);

      const response = await fetch('/api/balance');
      if (!response.ok) {
        throw new Error(`Failed to fetch balance: ${response.status}`);
      }

      const data: BalanceResponse = await response.json();
      setBalance(data.balance);
      setLastUpdated(new Date(data.timestamp));
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to fetch balance');
      console.error('Balance fetch error:', err);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    fetchBalance();
    const interval = setInterval(fetchBalance, 30000);
    return () => clearInterval(interval);
  }, []);

  const formatCurrency = (value: number) => {
    return new Intl.NumberFormat('en-US', {
      style: 'currency',
      currency: 'USD',
      minimumFractionDigits: 2,
      maximumFractionDigits: 6,
    }).format(value);
  };

  if (loading && !balance) {
    return (
      <div className="bg-slate-900/50 backdrop-blur-xl rounded-2xl border border-slate-800/50 p-6">
        <div className="flex items-center justify-center">
          <div className="w-6 h-6 border-2 border-blue-500/30 border-t-blue-500 rounded-full animate-spin mr-3"></div>
          <span className="text-slate-400">Loading balance...</span>
        </div>
      </div>
    );
  }

  if (error) {
    return (
      <div className="bg-slate-900/50 backdrop-blur-xl rounded-2xl border border-slate-800/50 p-6">
        <div className="flex items-center justify-center">
          <div className="text-red-400 text-sm">
            ⚠️ Balance unavailable: {error}
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="bg-slate-900/50 backdrop-blur-xl rounded-2xl border border-slate-800/50 p-6">
      <div className="flex items-center justify-between mb-6">
        <h3 className="text-lg font-semibold text-white">USDT Balance</h3>
        <button
          onClick={fetchBalance}
          className="text-sm text-blue-400 hover:text-blue-300 transition-colors cursor-pointer"
          disabled={loading}
        >
          {loading ? 'Refreshing...' : 'Refresh'}
        </button>
      </div>

      {balance && (
        <div className="space-y-4">
          {/* Main Balance */}
          <div className="flex items-center justify-between p-4 bg-slate-800/50 rounded-xl border border-slate-700/30">
            <span className="text-sm font-medium text-slate-400">Total Balance</span>
            <span className="text-xl font-bold text-white">
              {formatCurrency(balance.balance)}
            </span>
          </div>

          {/* Available Balance */}
          <div className="flex items-center justify-between p-4 bg-emerald-500/10 rounded-xl border border-emerald-500/20">
            <span className="text-sm font-medium text-emerald-400">Available</span>
            <span className="text-xl font-bold text-emerald-400">
              {formatCurrency(balance.available_balance)}
            </span>
          </div>

          {/* Locked Balance */}
          <div className="flex items-center justify-between p-4 bg-amber-500/10 rounded-xl border border-amber-500/20">
            <span className="text-sm font-medium text-amber-400">Locked</span>
            <span className="text-lg font-bold text-amber-400">
              {formatCurrency(balance.locked_balance)}
            </span>
          </div>

          {/* Margin Information */}
          {(balance.cross_order_margin > 0 || balance.cross_user_margin > 0) && (
            <div className="pt-4 border-t border-slate-700/30">
              <div className="text-xs text-slate-500 space-y-2">
                {balance.cross_order_margin > 0 && (
                  <div className="flex justify-between">
                    <span>Order Margin:</span>
                    <span className="text-slate-400">{formatCurrency(balance.cross_order_margin)}</span>
                  </div>
                )}
                {balance.cross_user_margin > 0 && (
                  <div className="flex justify-between">
                    <span>User Margin:</span>
                    <span className="text-slate-400">{formatCurrency(balance.cross_user_margin)}</span>
                  </div>
                )}
              </div>
            </div>
          )}

          {/* Last Updated */}
          {lastUpdated && (
            <div className="pt-4 border-t border-slate-700/30">
              <div className="text-xs text-slate-500 text-center">
                Last updated: {lastUpdated.toLocaleTimeString()}
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

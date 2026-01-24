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

    // Refresh balance every 30 seconds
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
      <div className="bg-white rounded-lg shadow-sm border border-gray-200 p-6">
        <div className="flex items-center justify-center">
          <div className="animate-spin rounded-full h-6 w-6 border-b-2 border-blue-500 mr-2"></div>
          <span className="text-gray-600">Loading balance...</span>
        </div>
      </div>
    );
  }

  if (error) {
    return (
      <div className="bg-white rounded-lg shadow-sm border border-gray-200 p-6">
        <div className="flex items-center justify-center">
          <div className="text-red-600 text-sm">
            ⚠️ Balance unavailable: {error}
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="bg-white rounded-lg shadow-sm border border-gray-200 p-6">
      <div className="flex items-center justify-between mb-4">
        <h3 className="text-lg font-semibold text-gray-900">USDT Balance</h3>
        <button
          onClick={fetchBalance}
          className="text-sm text-blue-600 hover:text-blue-800 underline"
          disabled={loading}
        >
          {loading ? 'Refreshing...' : 'Refresh'}
        </button>
      </div>

      {balance && (
        <div className="space-y-3">
          {/* Main Balance */}
          <div className="flex items-center justify-between p-3 bg-gray-50 rounded-lg">
            <span className="text-sm font-medium text-gray-700">Total Balance</span>
            <span className="text-lg font-bold text-gray-900">
              {formatCurrency(balance.balance)}
            </span>
          </div>

          {/* Available Balance */}
          <div className="flex items-center justify-between p-3 bg-green-50 rounded-lg">
            <span className="text-sm font-medium text-green-700">Available</span>
            <span className="text-lg font-bold text-green-800">
              {formatCurrency(balance.available_balance)}
            </span>
          </div>

          {/* Locked Balance */}
          <div className="flex items-center justify-between p-3 bg-yellow-50 rounded-lg">
            <span className="text-sm font-medium text-yellow-700">Locked</span>
            <span className="text-sm font-bold text-yellow-800">
              {formatCurrency(balance.locked_balance)}
            </span>
          </div>

          {/* Margin Information */}
          {(balance.cross_order_margin > 0 || balance.cross_user_margin > 0) && (
            <div className="pt-2 border-t border-gray-200">
              <div className="text-xs text-gray-600 space-y-1">
                {balance.cross_order_margin > 0 && (
                  <div className="flex justify-between">
                    <span>Order Margin:</span>
                    <span>{formatCurrency(balance.cross_order_margin)}</span>
                  </div>
                )}
                {balance.cross_user_margin > 0 && (
                  <div className="flex justify-between">
                    <span>User Margin:</span>
                    <span>{formatCurrency(balance.cross_user_margin)}</span>
                  </div>
                )}
              </div>
            </div>
          )}

          {/* Last Updated */}
          {lastUpdated && (
            <div className="pt-2 border-t border-gray-200">
              <div className="text-xs text-gray-500 text-center">
                Last updated: {lastUpdated.toLocaleTimeString()}
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
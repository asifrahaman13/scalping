'use client';

import { useState, useEffect } from 'react';
import TradeSummaryChart from './TradeSummaryChart';
import BalanceDisplay from './BalanceDisplay';

interface TradeRecord {
  _id: string;
  symbol: string;
  direction: string;
  entry_price?: number;
  stop_loss_price?: number;
  take_profit_price?: number;
  status: string;
  timestamp: string;
  market_structure?: string;
  position_status?: string;
  comment?: string;
  order_id?: string;
  poi_zone?: {
    low?: number;
    high?: number;
    type?: string;
    confidence?: number;
    size_percent?: number;
  };
  risk_reward_ratio?: number;
  tp_distance?: number;
  sl_distance?: number;
}

interface PaginationInfo {
  currentPage: number;
  totalPages: number;
  totalCount: number;
  limit: number;
  hasNextPage: boolean;
  hasPrevPage: boolean;
  nextPage: number | null;
  prevPage: number | null;
}

interface ApiResponse {
  trades: TradeRecord[];
  pagination: PaginationInfo;
}

export default function TradeDashboard() {
  const [trades, setTrades] = useState<TradeRecord[]>([]);
  const [pagination, setPagination] = useState<PaginationInfo | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  // Filter states
  const [filters, setFilters] = useState({
    symbol: '',
    direction: '',
    status: '',
    marketStructure: '',
    orderId: '',
    positionStatus: '',
    comment: '',
  });

  // Pagination state
  const [currentPage, setCurrentPage] = useState(1);
  const [limit] = useState(10);

  const fetchTrades = async (page: number = 1) => {
    setLoading(true);
    setError(null);

    try {
      const params = new URLSearchParams({
        page: page.toString(),
        limit: limit.toString(),
        ...Object.fromEntries(
          Object.entries(filters).filter(([_, value]) => value !== '')
        ),
      });

      const response = await fetch(`/api/trades?${params}`);
      if (!response.ok) {
        throw new Error('Failed to fetch trades');
      }

      const data: ApiResponse = await response.json();
      setTrades(data.trades);
      setPagination(data.pagination);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'An error occurred');
    } finally {
      setLoading(false);
    }
  };

  const updateTradeStatus = async (tradeId: string, status: string) => {
    try {
      const response = await fetch(`/api/trades/${tradeId}/status`, {
        method: 'PUT',
        headers: {
          'Content-Type': 'application/json',
        },
        body: JSON.stringify({ status }),
      });

      if (!response.ok) {
        const errorText = await response.text();
        throw new Error(`Failed to update trade status: ${response.status} - ${errorText}`);
      }

      // Update the local state
      setTrades(prevTrades =>
        prevTrades.map(trade =>
          trade._id === tradeId
            ? { ...trade, position_status: status }
            : trade
        )
      );
    } catch (err) {
      console.error('Error updating trade status:', err);
      // You might want to show an error message to the user here
    }
  };

  const updateTradeComment = async (tradeId: string, comment: string) => {
    try {
      const response = await fetch(`/api/trades/${tradeId}/comment`, {
        method: 'PUT',
        headers: {
          'Content-Type': 'application/json',
        },
        body: JSON.stringify({ comment }),
      });

      if (!response.ok) {
        const errorText = await response.text();
        throw new Error(`Failed to update trade comment: ${response.status} - ${errorText}`);
      }

      // Update the local state
      setTrades(prevTrades =>
        prevTrades.map(trade =>
          trade._id === tradeId
            ? { ...trade, comment: comment }
            : trade
        )
      );
    } catch (err) {
      console.error('Error updating trade comment:', err);
      // You might want to show an error message to the user here
    }
  };

  useEffect(() => {
    fetchTrades(currentPage);
  }, [currentPage, filters]);

  const handleFilterChange = (key: string, value: string) => {
    setFilters(prev => ({ ...prev, [key]: value }));
    setCurrentPage(1); // Reset to first page when filters change
  };

  const handlePageChange = (page: number) => {
    setCurrentPage(page);
  };

  const formatCurrency = (value: number) => {
    return new Intl.NumberFormat('en-US', {
      style: 'currency',
      currency: 'USD',
      minimumFractionDigits: 2,
      maximumFractionDigits: 6,
    }).format(value);
  };

  const formatPercentage = (value: number) => {
    return `${value.toFixed(2)}%`;
  };

  const formatDate = (timestamp: string) => {
    return new Date(timestamp).toLocaleString('en-US', {
      year: 'numeric',
      month: 'short',
      day: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
    });
  };

  const getStatusColor = (status: string) => {
    switch (status.toLowerCase()) {
      case 'filled':
      case 'executed':
        return 'bg-green-100 text-green-800';
      case 'pending':
        return 'bg-yellow-100 text-yellow-800';
      case 'cancelled':
      case 'rejected':
        return 'bg-red-100 text-red-800';
      default:
        return 'bg-gray-100 text-gray-800';
    }
  };

  const getDirectionColor = (direction: string) => {
    switch (direction.toLowerCase()) {
      case 'long':
        return 'bg-green-100 text-green-800';
      case 'short':
        return 'bg-red-100 text-red-800';
      default:
        return 'bg-gray-100 text-gray-800';
    }
  };

  const getZoneTypeColor = (type: string) => {
    switch (type.toLowerCase()) {
      case 'support':
        return 'bg-green-100 text-green-800';
      case 'resistance':
        return 'bg-purple-100 text-purple-800';
      default:
        return 'bg-gray-100 text-gray-800';
    }
  };

  if (loading && trades.length === 0) {
    return (
      <div className="flex items-center justify-center min-h-screen bg-gray-50">
        <div className="animate-spin rounded-full h-32 w-32 border-b-2 border-blue-500"></div>
      </div>
    );
  }

  if (error) {
    return (
      <div className="flex items-center justify-center min-h-screen bg-gray-50">
        <div className="text-center">
          <div className="text-red-500 text-xl font-semibold mb-2">Error</div>
          <div className="text-gray-600">{error}</div>
          <button
            onClick={() => fetchTrades(currentPage)}
            className="mt-4 px-4 py-2 bg-blue-500 hover:bg-blue-600 text-white rounded transition-colors duration-200"
          >
            Try Again
          </button>
        </div>
      </div>
    );
  }

  return (
    <div className="min-h-screen bg-gray-50 p-6">
      <div className="max-w-7xl mx-auto">
        {/* Header */}
        <div className="bg-white rounded-lg shadow-sm border border-gray-200 p-6 mb-6">
          <h1 className="text-3xl font-bold text-gray-900 mb-2">Smart Money Trading Dashboard</h1>
          <p className="text-gray-600">Monitor your algorithmic trading performance and POI zone analysis</p>
        </div>

        {/* Recent Trades Section */}
        <div>

        {/* Filters */}
        <div className="bg-white rounded-lg shadow-sm border border-gray-200 p-6 mb-6">
          <h2 className="text-lg font-semibold text-gray-900 mb-4">Filters</h2>
          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 gap-4">
            <div>
              <label className="block text-sm font-medium text-gray-700 mb-1">Symbol</label>
              <input
                type="text"
                value={filters.symbol}
                onChange={(e) => handleFilterChange('symbol', e.target.value)}
                placeholder="e.g., BTCUSDT"
                className="w-full px-3 py-2 border border-gray-300 rounded-md bg-white text-gray-900 placeholder-gray-500 focus:outline-none focus:ring-2 focus:ring-blue-500"
              />
            </div>
            <div>
              <label className="block text-sm font-medium text-gray-700 mb-1">Direction</label>
              <select
                value={filters.direction}
                onChange={(e) => handleFilterChange('direction', e.target.value)}
                className="w-full px-3 py-2 border border-gray-300 rounded-md bg-white text-gray-900 focus:outline-none focus:ring-2 focus:ring-blue-500"
              >
                <option value="">All</option>
                <option value="long">Long</option>
                <option value="short">Short</option>
              </select>
            </div>
            <div>
              <label className="block text-sm font-medium text-gray-700 mb-1">Status</label>
              <select
                value={filters.status}
                onChange={(e) => handleFilterChange('status', e.target.value)}
                className="w-full px-3 py-2 border border-gray-300 rounded-md bg-white text-gray-900 focus:outline-none focus:ring-2 focus:ring-blue-500"
              >
                <option value="">All</option>
                <option value="executed">Executed</option>
                <option value="pending">Pending</option>
                <option value="cancelled">Cancelled</option>
              </select>
            </div>
            <div>
              <label className="block text-sm font-medium text-gray-700 mb-1">Order ID</label>
              <input
                type="text"
                value={filters.orderId}
                onChange={(e) => handleFilterChange('orderId', e.target.value)}
                placeholder="e.g., c87ca633-6218-44ea-900b-e86981358cbd"
                className="w-full px-3 py-2 border border-gray-300 rounded-md bg-white text-gray-900 placeholder-gray-500 focus:outline-none focus:ring-2 focus:ring-blue-500"
              />
            </div>
            <div>
              <label className="block text-sm font-medium text-gray-700 mb-1">Market Structure</label>
              <select
                value={filters.marketStructure}
                onChange={(e) => handleFilterChange('marketStructure', e.target.value)}
                className="w-full px-3 py-2 border border-gray-300 rounded-md bg-white text-gray-900 focus:outline-none focus:ring-2 focus:ring-blue-500"
              >
                <option value="">All</option>
                <option value="bullish">Bullish</option>
                <option value="bearish">Bearish</option>
                <option value="ranged">Ranged</option>
              </select>
            </div>
            <div>
              <label className="block text-sm font-medium text-gray-700 mb-1">Position Status</label>
              <select
                value={filters.positionStatus}
                onChange={(e) => handleFilterChange('positionStatus', e.target.value)}
                className="w-full px-3 py-2 border border-gray-300 rounded-md bg-white text-gray-900 focus:outline-none focus:ring-2 focus:ring-blue-500"
              >
                <option value="">All</option>
                <option value="open">Open</option>
                <option value="win">Win</option>
                <option value="loss">Loss</option>
              </select>
            </div>
            <div>
              <label className="block text-sm font-medium text-gray-700 mb-1">Comment Search</label>
              <input
                type="text"
                value={filters.comment}
                onChange={(e) => handleFilterChange('comment', e.target.value)}
                placeholder="Search in comments..."
                className="w-full px-3 py-2 border border-gray-300 rounded-md bg-white text-gray-900 placeholder-gray-500 focus:outline-none focus:ring-2 focus:ring-blue-500"
              />
            </div>
          </div>
        </div>


        {/* Trades Table */}
        <div className="bg-white rounded-lg shadow-sm border border-gray-200 overflow-hidden">
          <div className="px-4 py-4 border-b border-gray-200">
            <h2 className="text-lg font-semibold text-gray-900">Recent Trades</h2>
          </div>

          {loading ? (
            <div className="flex items-center justify-center py-12">
              <div className="animate-spin rounded-full h-8 w-8 border-b-2 border-blue-500"></div>
            </div>
          ) : trades.length === 0 ? (
            <div className="text-center py-12">
              <div className="text-gray-500 text-lg">No trades found</div>
              <div className="text-gray-400 text-sm mt-2">Try adjusting your filters</div>
            </div>
          ) : (
            <div className="overflow-x-auto scrollbar-thin scrollbar-thumb-gray-300 scrollbar-track-gray-100">
              <table className="min-w-full divide-y divide-gray-200 table-fixed">
                <thead className="bg-gray-50">
                  <tr>
                    <th className="px-4 py-3 text-left text-xs font-medium text-gray-500 uppercase tracking-wider w-32">
                      Order ID
                    </th>
                    <th className="px-4 py-3 text-left text-xs font-medium text-gray-500 uppercase tracking-wider w-40">
                      Symbol & Time
                    </th>
                    <th className="px-4 py-3 text-left text-xs font-medium text-gray-500 uppercase tracking-wider w-20">
                      Direction
                    </th>
                    <th className="px-4 py-3 text-left text-xs font-medium text-gray-500 uppercase tracking-wider w-28">
                      Entry Price
                    </th>
                    <th className="px-4 py-3 text-left text-xs font-medium text-gray-500 uppercase tracking-wider w-28">
                      POI Zone
                    </th>
                    <th className="px-4 py-3 text-left text-xs font-medium text-gray-500 uppercase tracking-wider w-24">
                      Risk/Reward
                    </th>
                    <th className="px-4 py-3 text-left text-xs font-medium text-gray-500 uppercase tracking-wider w-24">
                      Market Structure
                    </th>
                    <th className="px-4 py-3 text-left text-xs font-medium text-gray-500 uppercase tracking-wider w-20">
                      Position Status
                    </th>
                    <th className="px-4 py-3 text-left text-xs font-medium text-gray-500 uppercase tracking-wider w-72">
                      Comment
                    </th>
                  </tr>
                </thead>
                <tbody className="bg-white divide-y divide-gray-200">
                  {trades.map((trade) => (
                    <tr key={trade._id} className="hover:bg-gray-50 transition-colors duration-150">
                      <td className="px-4 py-4">
                        <div className="flex items-center space-x-2">
                          <span className="text-xs font-mono text-gray-600 truncate max-w-[100px]" title={trade.order_id}>
                            {trade.order_id ? `${trade.order_id.slice(0, 8)}...` : 'N/A'}
                          </span>
                          <button
                            onClick={() => {
                              navigator.clipboard.writeText(trade.order_id || '');
                              // You could add a toast notification here
                            }}
                            className="text-gray-400 hover:text-gray-600 transition-colors duration-200 cursor-pointer"
                            title="Copy Order ID"
                          >
                            <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M8 16H6a2 2 0 01-2-2V6a2 2 0 012-2h8a2 2 0 012 2v2m-6 12h8a2 2 0 002-2v-8a2 2 0 00-2-2h-8a2 2 0 00-2 2v8a2 2 0 002 2z" />
                            </svg>
                          </button>
                        </div>
                      </td>
                      <td className="px-4 py-4">
                        <div className="flex flex-col">
                          <div className="text-sm font-medium text-gray-900">{trade.symbol}</div>
                          <div className="text-sm text-gray-500">{formatDate(trade.timestamp)}</div>
                        </div>
                      </td>
                      <td className="px-4 py-4">
                        <span className={`inline-flex px-2 py-1 text-xs font-semibold rounded-full ${getDirectionColor(trade.direction)}`}>
                          {trade.direction.toUpperCase()}
                        </span>
                      </td>
                      <td className="px-4 py-4 whitespace-nowrap">
                        <div className="text-sm font-medium text-gray-900">
                          {trade.entry_price ? formatCurrency(trade.entry_price) : 'N/A'}
                        </div>
                        <div className="text-xs text-gray-500">
                          SL: {trade.stop_loss_price ? formatCurrency(trade.stop_loss_price) : 'N/A'}
                        </div>
                        <div className="text-xs text-gray-500">
                          TP: {trade.take_profit_price ? formatCurrency(trade.take_profit_price) : 'N/A'}
                        </div>
                      </td>
                      <td className="px-4 py-4 whitespace-nowrap">
                        <div className="flex flex-col">
                          {trade.poi_zone ? (
                            <>
                              <span className={`inline-flex px-2 py-1 text-xs font-semibold rounded-full mb-1 ${getZoneTypeColor(trade.poi_zone.type || 'unknown')}`}>
                                {(trade.poi_zone.type || 'UNKNOWN').toUpperCase()}
                              </span>
                              <div className="text-xs text-gray-500">
                                {formatCurrency(trade.poi_zone.low || 0)} - {formatCurrency(trade.poi_zone.high || 0)}
                              </div>
                              <div className="text-xs text-gray-500">
                                Conf: {(trade.poi_zone.confidence || 0).toFixed(2)} | Size: {formatPercentage(trade.poi_zone.size_percent || 0)}
                              </div>
                            </>
                          ) : (
                            <div className="text-xs text-gray-500">
                              No POI zone data available
                            </div>
                          )}
                        </div>
                      </td>
                      <td className="px-4 py-4 whitespace-nowrap">
                        <div className="text-sm font-medium text-gray-900">
                          {trade.risk_reward_ratio ? trade.risk_reward_ratio.toFixed(2) : 'N/A'}
                        </div>
                        <div className="text-xs text-gray-500">
                          TP Dist: {trade.tp_distance ? formatCurrency(trade.tp_distance) : 'N/A'}
                        </div>
                        <div className="text-xs text-gray-500">
                          SL Dist: {trade.sl_distance ? formatCurrency(trade.sl_distance) : 'N/A'}
                        </div>
                      </td>
                      <td className="px-4 py-4">
                        <span className={`inline-flex px-2 py-1 text-xs font-semibold rounded-full capitalize ${
                          trade.market_structure === 'bullish'
                            ? 'bg-green-100 text-green-800'
                            : trade.market_structure === 'bearish'
                            ? 'bg-red-100 text-red-800'
                            : 'bg-blue-100 text-blue-800'
                        }`}>
                          {trade.market_structure || 'Unknown'}
                        </span>
                      </td>
                      <td className="px-4 py-4">
                        <div className="flex flex-col space-y-2">
                          <span className={`inline-flex px-2 py-1 text-xs font-semibold rounded-full ${getStatusColor(trade.status || 'unknown')}`}>
                            {(trade.status || 'UNKNOWN').toUpperCase()}
                          </span>
                          <select
                            value={trade.position_status || 'open'}
                            onChange={(e) => updateTradeStatus(trade._id, e.target.value)}
                            className={`text-xs px-2 py-1 rounded border focus:outline-none focus:ring-1 transition-colors cursor-pointer ${
                              trade.position_status === 'win'
                                ? 'bg-green-100 text-green-800 border-green-300'
                                : trade.position_status === 'loss'
                                ? 'bg-red-100 text-red-800 border-red-300'
                                : 'bg-gray-100 text-gray-800 border-gray-300'
                            }`}
                          >
                            <option value="open">Open</option>
                            <option value="win">Win</option>
                            <option value="loss">Loss</option>
                          </select>
                        </div>
                      </td>
                      <td className="px-4 py-4">
                        <textarea
                          value={trade.comment || ''}
                          onChange={(e) => updateTradeComment(trade._id, e.target.value)}
                          placeholder="Add detailed trading notes, strategy analysis, market conditions, lessons learned, follow-up actions..."
                          className="w-full min-h-[80px] text-sm px-3 py-2 border border-gray-300 rounded focus:outline-none focus:ring-1 focus:ring-blue-500 focus:border-blue-500 resize-none leading-relaxed"
                          rows={4}
                        />
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>

        {/* Pagination */}
        {pagination && pagination.totalPages > 1 && (
          <div className="bg-white rounded-lg shadow-sm border border-gray-200 p-6 mt-6">
            <div className="flex items-center justify-between">
              <div className="text-sm text-gray-700">
                Showing {((pagination.currentPage - 1) * pagination.limit) + 1} to{' '}
                {Math.min(pagination.currentPage * pagination.limit, pagination.totalCount)} of{' '}
                {pagination.totalCount} results
              </div>
              <div className="flex items-center space-x-2">
                <button
                  onClick={() => handlePageChange(pagination.currentPage - 1)}
                  disabled={!pagination.hasPrevPage}
                  className="px-3 py-2 text-sm font-medium text-gray-500 bg-white border border-gray-300 rounded-md hover:bg-gray-50 disabled:opacity-50 disabled:cursor-not-allowed transition-colors duration-200"
                >
                  Previous
                </button>

                {/* Page numbers */}
                <div className="flex space-x-1">
                  {Array.from({ length: Math.min(5, pagination.totalPages) }, (_, i) => {
                    const pageNum = Math.max(1, Math.min(pagination.totalPages - 4, pagination.currentPage - 2)) + i;
                    if (pageNum > pagination.totalPages) return null;

                    return (
                      <button
                        key={pageNum}
                        onClick={() => handlePageChange(pageNum)}
                        className={`px-3 py-2 text-sm font-medium rounded-md transition-colors duration-200 ${
                          pageNum === pagination.currentPage
                            ? 'text-blue-600 bg-blue-50 border border-blue-300'
                            : 'text-gray-500 bg-white border border-gray-300 hover:bg-gray-50'
                        }`}
                      >
                        {pageNum}
                      </button>
                    );
                  })}
                </div>

                <button
                  onClick={() => handlePageChange(pagination.currentPage + 1)}
                  disabled={!pagination.hasNextPage}
                  className="px-3 py-2 text-sm font-medium text-gray-500 bg-white border border-gray-300 rounded-md hover:bg-gray-50 disabled:opacity-50 disabled:cursor-not-allowed transition-colors duration-200"
                >
                  Next
                </button>
              </div>
            </div>
          </div>
        )}
        </div>
      </div>
    </div>
  );
}
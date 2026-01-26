'use client';

import { useState, useEffect } from 'react';
import TradeDashboard from '../components/TradeDashboard';

export default function TradesPage() {
  return (
    <div className="min-h-screen bg-gray-50 flex flex-col items-center">
      <div className="w-full max-w-7xl mx-auto p-6">
        {/* Header */}
        <div className="mb-8">
          <h1 className="text-3xl font-bold text-gray-900 mb-2">Recent Trades</h1>
          <p className="text-gray-600">Detailed view of your trading activity</p>
        </div>

        {/* Trades Content */}
        <TradeDashboard />
      </div>
    </div>
  );
}
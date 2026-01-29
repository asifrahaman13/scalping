'use client';

import { useState, useEffect } from 'react';
import TradeDashboard from '../components/TradeDashboard';

export default function TradesPage() {
  return (
    <div className="min-h-screen bg-slate-950">
      {/* Gradient background effect */}
      <div className="fixed inset-0 bg-gradient-to-br from-blue-600/5 via-transparent to-purple-600/5 pointer-events-none" />
      
      <div className="relative w-full px-6 py-6">
        {/* Header */}
        <div className="mb-8">
          <h1 className="text-3xl font-bold bg-gradient-to-r from-white to-slate-400 bg-clip-text text-transparent mb-2">
            Recent Trades
          </h1>
          <p className="text-slate-500">Detailed view of your trading activity</p>
        </div>

        {/* Trades Content */}
        <TradeDashboard />
      </div>
    </div>
  );
}

import { NextRequest, NextResponse } from 'next/server';
import Redis from 'ioredis';

const REDIS_HOST = process.env.REDIS_HOST || 'localhost';
const REDIS_PORT = parseInt(process.env.REDIS_PORT || '6379');
const REDIS_PASSWORD = process.env.REDIS_PASSWORD || undefined;
const REDIS_DB = parseInt(process.env.REDIS_DB || '0');
const KEY_PREFIX = process.env.REDIS_KEY_PREFIX || 'smc';

interface DirectionData {
  symbol: string;
  direction: string;
  timestamp: string;
  timeframe: string;
  candles_analyzed: number;
  filtered_highs: Array<{ index: number; price: number }>;
  filtered_lows: Array<{ index: number; price: number }>;
  last_candle?: {
    timestamp: string;
    open: number;
    high: number;
    low: number;
    close: number;
    volume: number;
  };
}

function getRedisClient(): Redis {
  return new Redis({
    host: REDIS_HOST,
    port: REDIS_PORT,
    password: REDIS_PASSWORD,
    db: REDIS_DB,
    lazyConnect: true,
  });
}

export async function GET(request: NextRequest) {
  const redis = getRedisClient();
  
  try {
    await redis.connect();
    
    // Get all direction keys
    const pattern = `${KEY_PREFIX}:direction:*`;
    const keys = await redis.keys(pattern);
    
    if (keys.length === 0) {
      await redis.quit();
      return NextResponse.json({ directions: [], count: 0 });
    }
    
    // Get all direction data
    const directions: DirectionData[] = [];
    
    for (const key of keys) {
      const data = await redis.get(key);
      if (data) {
        try {
          const parsed = JSON.parse(data) as DirectionData;
          directions.push(parsed);
        } catch (e) {
          console.error(`Failed to parse direction data for key ${key}:`, e);
        }
      }
    }
    
    // Sort by symbol
    directions.sort((a, b) => a.symbol.localeCompare(b.symbol));
    
    await redis.quit();
    
    return NextResponse.json({
      directions,
      count: directions.length,
    });
  } catch (error) {
    console.error('Error fetching directions:', error);
    try {
      await redis.quit();
    } catch (e) {
      // Ignore quit errors
    }
    return NextResponse.json(
      { error: 'Failed to fetch directions', details: String(error) },
      { status: 500 }
    );
  }
}

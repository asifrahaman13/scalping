import { NextRequest, NextResponse } from 'next/server';
import Redis from 'ioredis';

const REDIS_HOST = process.env.REDIS_HOST || 'localhost';
const REDIS_PORT = parseInt(process.env.REDIS_PORT || '6379');
const REDIS_PASSWORD = process.env.REDIS_PASSWORD || undefined;
const REDIS_DB = parseInt(process.env.REDIS_DB || '0');
const KEY_PREFIX = process.env.REDIS_KEY_PREFIX || 'smc';
const DIRECTION_TTL = parseInt(process.env.DIRECTION_TTL || '30000'); // Default 30000 seconds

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
  manual_override?: boolean;
  override_by?: string;
  override_timestamp?: string;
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

function getDirectionKey(symbol: string): string {
  return `${KEY_PREFIX}:direction:${symbol}`;
}

// GET - Get direction for a specific symbol
export async function GET(
  request: NextRequest,
  { params }: { params: Promise<{ symbol: string }> }
) {
  const { symbol } = await params;
  const redis = getRedisClient();
  
  try {
    await redis.connect();
    
    const key = getDirectionKey(symbol.toUpperCase());
    const data = await redis.get(key);
    
    await redis.quit();
    
    if (!data) {
      return NextResponse.json(
        { error: 'Direction not found for symbol', symbol },
        { status: 404 }
      );
    }
    
    const parsed = JSON.parse(data) as DirectionData;
    return NextResponse.json(parsed);
  } catch (error) {
    console.error(`Error fetching direction for ${symbol}:`, error);
    try {
      await redis.quit();
    } catch (e) {
      // Ignore quit errors
    }
    return NextResponse.json(
      { error: 'Failed to fetch direction', details: String(error) },
      { status: 500 }
    );
  }
}

// PUT - Update direction for a specific symbol (manual override)
export async function PUT(
  request: NextRequest,
  { params }: { params: Promise<{ symbol: string }> }
) {
  const { symbol } = await params;
  const redis = getRedisClient();
  
  try {
    const body = await request.json();
    const { direction } = body;
    
    // Validate direction
    const validDirections = ['bullish', 'bearish', 'ranged'];
    if (!direction || !validDirections.includes(direction.toLowerCase())) {
      return NextResponse.json(
        { error: 'Invalid direction. Must be: bullish, bearish, or ranged' },
        { status: 400 }
      );
    }
    
    await redis.connect();
    
    const key = getDirectionKey(symbol.toUpperCase());
    const existingData = await redis.get(key);
    
    let updatedData: DirectionData;
    
    if (existingData) {
      // Update existing data
      const parsed = JSON.parse(existingData) as DirectionData;
      updatedData = {
        ...parsed,
        direction: direction.toLowerCase(),
        manual_override: true,
        override_timestamp: new Date().toISOString(),
      };
    } else {
      // Create new entry
      updatedData = {
        symbol: symbol.toUpperCase(),
        direction: direction.toLowerCase(),
        timestamp: new Date().toISOString(),
        timeframe: '4h',
        candles_analyzed: 0,
        filtered_highs: [],
        filtered_lows: [],
        manual_override: true,
        override_timestamp: new Date().toISOString(),
      };
    }
    
    // Store with TTL
    await redis.setex(key, DIRECTION_TTL, JSON.stringify(updatedData));
    
    await redis.quit();
    
    return NextResponse.json({
      success: true,
      message: `Direction for ${symbol.toUpperCase()} updated to ${direction}`,
      data: updatedData,
    });
  } catch (error) {
    console.error(`Error updating direction for ${symbol}:`, error);
    try {
      await redis.quit();
    } catch (e) {
      // Ignore quit errors
    }
    return NextResponse.json(
      { error: 'Failed to update direction', details: String(error) },
      { status: 500 }
    );
  }
}

// DELETE - Remove manual override (will be replaced by Service A on next analysis)
export async function DELETE(
  request: NextRequest,
  { params }: { params: Promise<{ symbol: string }> }
) {
  const { symbol } = await params;
  const redis = getRedisClient();
  
  try {
    await redis.connect();
    
    const key = getDirectionKey(symbol.toUpperCase());
    const existingData = await redis.get(key);
    
    if (!existingData) {
      await redis.quit();
      return NextResponse.json(
        { error: 'Direction not found for symbol', symbol },
        { status: 404 }
      );
    }
    
    // Remove the key - Service A will recreate it on next analysis
    await redis.del(key);
    
    await redis.quit();
    
    return NextResponse.json({
      success: true,
      message: `Direction for ${symbol.toUpperCase()} deleted. Service A will recreate on next analysis.`,
    });
  } catch (error) {
    console.error(`Error deleting direction for ${symbol}:`, error);
    try {
      await redis.quit();
    } catch (e) {
      // Ignore quit errors
    }
    return NextResponse.json(
      { error: 'Failed to delete direction', details: String(error) },
      { status: 500 }
    );
  }
}

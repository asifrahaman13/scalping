import { NextRequest, NextResponse } from 'next/server';
import { MongoClient } from 'mongodb';

const MONGODB_URI = process.env.MONGODB_URI || 'mongodb://localhost:27017';
const DATABASE_NAME = process.env.DATABASE_NAME || 'smart_money_trading';

interface TradeRecord {
  _id: string;
  symbol: string;
  direction: string;
  pattern_type?: string;  // "swing_point" | "displacement" | "breakout_candle"
  entry_price?: number;
  stop_loss_price?: number;
  take_profit_price?: number;
  status: string;
  timestamp: string;
  market_structure?: string;
  trend_direction?: string;
  poi_zone?: {
    low: number;
    high: number;
    type: string;
    confidence: number;
    size_percent?: number;
  };
  risk_reward_ratio?: number;
  tp_distance?: number;
  sl_distance?: number;
  ideal_risk_reward_ratio?: number;
  position_status?: string;
  comment?: string;
  order_id?: string;
  // SL/TP levels and adaptive TP (from Service C)
  pattern_sl_price?: number;
  atr?: number;
  sl_atr_ratio?: number;
  tp_multiplier_used?: number;
  tp_multiplier_source?: string;  // "adaptive" | "fixed"
}

export async function GET(request: NextRequest) {
  try {
    const { searchParams } = new URL(request.url);

    // Pagination parameters
    const page = parseInt(searchParams.get('page') || '1');
    const limit = parseInt(searchParams.get('limit') || '10');
    const skip = (page - 1) * limit;

    // Filtering parameters
    const symbol = searchParams.get('symbol');
    const direction = searchParams.get('direction');
    const status = searchParams.get('status');
    const marketStructure = searchParams.get('marketStructure');
    const orderId = searchParams.get('orderId');

    // Sorting parameters
    const sortBy = searchParams.get('sortBy') || 'timestamp';
    const sortOrder = searchParams.get('sortOrder') || 'desc';

    const client = new MongoClient(MONGODB_URI);
    await client.connect();

    const db = client.db(DATABASE_NAME);
    const collection = db.collection('orders');

    // Build filter query
    const filter: any = {};
    if (symbol) filter.symbol = symbol;
    if (direction) filter.direction = direction;
    if (status) filter.status = status;
    if (marketStructure) filter.market_structure = marketStructure;
    if (orderId) filter.order_id = orderId;
    const positionStatus = searchParams.get('positionStatus');
    if (positionStatus) {
      if (positionStatus === 'open') {
        // "open" means position_status is "open", null, or field doesn't exist
        filter.$or = [
          { position_status: 'open' },
          { position_status: null },
          { position_status: { $exists: false } }
        ];
      } else {
        filter.position_status = positionStatus;
      }
    }
    const patternType = searchParams.get('patternType');
    if (patternType) filter.pattern_type = patternType;
    const comment = searchParams.get('comment');
    if (comment) filter.comment = { $regex: comment, $options: 'i' };

    // Build sort query
    const sort: any = {};
    sort[sortBy] = sortOrder === 'desc' ? -1 : 1;

    // Get total count for pagination
    const totalCount = await collection.countDocuments(filter);

    // Get trades with pagination
    const trades = await collection
      .find(filter)
      .sort(sort)
      .skip(skip)
      .limit(limit)
      .toArray();

    // Convert ObjectIds to strings for frontend
    const serializedTrades = trades.map(trade => ({
      ...trade,
      // Backward-compatible fallback for older trades missing market_structure:
      // infer from POI zone type if possible (support->bullish, resistance->bearish).
      market_structure: trade.market_structure ?? trade.trend_direction ?? (
        trade.poi_zone?.type?.toLowerCase?.() === 'support' || trade.poi_zone?.type?.toLowerCase?.() === 'demand'
          ? 'bullish'
          : trade.poi_zone?.type?.toLowerCase?.() === 'resistance' || trade.poi_zone?.type?.toLowerCase?.() === 'supply'
            ? 'bearish'
            : undefined
      ),
      _id: trade._id.toString(),
    }));

    await client.close();

    // Calculate pagination info
    const totalPages = Math.ceil(totalCount / limit);
    const hasNextPage = page < totalPages;
    const hasPrevPage = page > 1;

    return NextResponse.json({
      trades: serializedTrades,
      pagination: {
        currentPage: page,
        totalPages,
        totalCount,
        limit,
        hasNextPage,
        hasPrevPage,
        nextPage: hasNextPage ? page + 1 : null,
        prevPage: hasPrevPage ? page - 1 : null,
      },
    });
  } catch (error) {
    console.error('Error fetching trades:', error);
    return NextResponse.json(
      { error: 'Failed to fetch trades' },
      { status: 500 }
    );
  }
}
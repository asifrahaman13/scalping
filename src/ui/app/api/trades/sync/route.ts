import { NextRequest, NextResponse } from 'next/server';
import { MongoClient } from 'mongodb';
import crypto from 'crypto';

const MONGODB_URI = process.env.MONGODB_URI || 'mongodb://localhost:27017';
const DATABASE_NAME = process.env.DATABASE_NAME || 'smart_money_trading';

// CoinDCX API credentials from environment
const COINDCX_API_KEY = process.env.COINDCX_API_KEY || '';
const COINDCX_API_SECRET = process.env.COINDCX_API_SECRET || '';

interface CoinDCXOrder {
  id: string;
  order_type: string;
  status: string;
  pair: string;
  side: string;
  avg_price: number;
  total_quantity: number;
  remaining_quantity: number;
  fee_amount: number;
  created_at: number;
  updated_at: number;
  client_order_id?: string;
}

interface SyncResult {
  synced: number;
  wins: number;
  losses: number;
  errors: string[];
}

/**
 * Fetches filled orders from CoinDCX API
 */
async function fetchCoinDCXOrders(): Promise<CoinDCXOrder[]> {
  if (!COINDCX_API_KEY || !COINDCX_API_SECRET) {
    throw new Error('CoinDCX API credentials not configured');
  }

  const timestamp = Date.now();
  const body = {
    timestamp: timestamp,
    status: 'filled',
    page: '1',
    size: '200',
    margin_currency_short_name: ['USDT'],
  };

  const jsonBody = JSON.stringify(body);
  const signature = crypto
    .createHmac('sha256', COINDCX_API_SECRET)
    .update(jsonBody)
    .digest('hex');

  const response = await fetch(
    'https://api.coindcx.com/exchange/v1/derivatives/futures/orders',
    {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'X-AUTH-APIKEY': COINDCX_API_KEY,
        'X-AUTH-SIGNATURE': signature,
      },
      body: jsonBody,
    }
  );

  if (!response.ok) {
    const errorText = await response.text();
    throw new Error(`CoinDCX API error: ${response.status} - ${errorText}`);
  }

  return response.json();
}

/**
 * Determines if an order is a win or loss based on order_type
 */
function determineOutcome(orderType: string): 'win' | 'loss' | null {
  // Win conditions: take profit orders
  if (
    orderType === 'take_profit_market' ||
    orderType === 'take_profit_limit'
  ) {
    return 'win';
  }

  // Loss conditions: stop loss orders
  if (orderType === 'stop_market' || orderType === 'stop_limit') {
    return 'loss';
  }

  // Other order types (market, limit) - not a closing order
  return null;
}

/**
 * POST /api/trades/sync
 * Syncs trade outcomes from CoinDCX and updates MongoDB
 */
export async function POST(request: NextRequest) {
  const client = new MongoClient(MONGODB_URI);

  try {
    // Fetch orders from CoinDCX
    const orders = await fetchCoinDCXOrders();

    await client.connect();
    const db = client.db(DATABASE_NAME);
    const collection = db.collection('orders');

    const result: SyncResult = {
      synced: 0,
      wins: 0,
      losses: 0,
      errors: [],
    };

    // Process each order
    for (const order of orders) {
      try {
        const outcome = determineOutcome(order.order_type);

        // Skip if not a closing order (TP or SL)
        if (!outcome) {
          continue;
        }

        // Extract symbol from pair (e.g., "B-BTC_USDT" -> "BTCUSDT")
        const symbol = order.pair
          .replace('B-', '')
          .replace('_', '');

        // Find matching trade in database by client_order_id or symbol + timestamp proximity
        // First try to match by client_order_id if available
        let matchedTrade = null;

        if (order.client_order_id) {
          matchedTrade = await collection.findOne({
            order_id: order.client_order_id,
          });
        }

        // If no match by client_order_id, try to match by symbol and open status
        if (!matchedTrade) {
          // Find the most recent open trade for this symbol
          matchedTrade = await collection.findOne({
            symbol: symbol,
            position_status: { $in: ['open', null, undefined] },
          });
        }

        if (matchedTrade) {
          // Update the trade with outcome
          const updateResult = await collection.updateOne(
            { _id: matchedTrade._id },
            {
              $set: {
                position_status: outcome,
                closed_at: new Date(order.updated_at),
                closing_order_id: order.id,
                closing_order_type: order.order_type,
                closing_price: order.avg_price,
                fee_amount: order.fee_amount,
              },
            }
          );

          if (updateResult.modifiedCount > 0) {
            result.synced++;
            if (outcome === 'win') {
              result.wins++;
            } else {
              result.losses++;
            }
          }
        }
      } catch (orderError) {
        result.errors.push(
          `Error processing order ${order.id}: ${orderError instanceof Error ? orderError.message : 'Unknown error'}`
        );
      }
    }

    await client.close();

    return NextResponse.json({
      success: true,
      message: `Synced ${result.synced} trades (${result.wins} wins, ${result.losses} losses)`,
      result,
      totalOrdersProcessed: orders.length,
    });
  } catch (error) {
    await client.close();
    console.error('Error syncing trades:', error);
    return NextResponse.json(
      {
        success: false,
        error: error instanceof Error ? error.message : 'Failed to sync trades',
      },
      { status: 500 }
    );
  }
}

/**
 * GET /api/trades/sync
 * Returns sync status and last sync time
 */
export async function GET(request: NextRequest) {
  const client = new MongoClient(MONGODB_URI);

  try {
    await client.connect();
    const db = client.db(DATABASE_NAME);
    const collection = db.collection('orders');

    // Get counts of different position statuses
    const [totalTrades, wins, losses, openTrades] = await Promise.all([
      collection.countDocuments({}),
      collection.countDocuments({ position_status: 'win' }),
      collection.countDocuments({ position_status: 'loss' }),
      collection.countDocuments({
        position_status: { $in: ['open', null] },
      }),
    ]);

    await client.close();

    return NextResponse.json({
      totalTrades,
      wins,
      losses,
      openTrades,
      winRate: totalTrades > 0 ? ((wins / (wins + losses)) * 100).toFixed(2) : '0',
    });
  } catch (error) {
    await client.close();
    console.error('Error getting sync status:', error);
    return NextResponse.json(
      { error: 'Failed to get sync status' },
      { status: 500 }
    );
  }
}

import { NextRequest, NextResponse } from 'next/server';
import { MongoClient, ObjectId } from 'mongodb';

const MONGODB_URI = process.env.MONGODB_URI || 'mongodb://localhost:27017';
const DATABASE_NAME = process.env.DATABASE_NAME || 'smart_money_trading';

export async function PUT(
  request: NextRequest,
  { params }: { params: Promise<{ id: string }> }
) {
  try {
    const { id } = await params;
    const { status } = await request.json();

    if (!['open', 'win', 'loss'].includes(status)) {
      return NextResponse.json(
        { error: 'Invalid status. Must be open, win, or loss' },
        { status: 400 }
      );
    }

    // Validate ObjectId format
    if (!ObjectId.isValid(id)) {
      return NextResponse.json(
        { error: 'Invalid trade ID format' },
        { status: 400 }
      );
    }

    const client = new MongoClient(MONGODB_URI);
    await client.connect();

    const db = client.db(DATABASE_NAME);
    const collection = db.collection('orders');

    const result = await collection.updateOne(
      { _id: new ObjectId(id) },
      {
        $set: {
          position_status: status,
          updated_at: new Date().toISOString()
        }
      }
    );

    await client.close();

    if (result.matchedCount === 0) {
      return NextResponse.json(
        { error: 'Trade not found' },
        { status: 404 }
      );
    }

    return NextResponse.json({
      success: true,
      message: 'Trade status updated successfully'
    });

  } catch (error) {
    console.error('Error updating trade status:', error);
    console.error('Error details:', error instanceof Error ? error.message : error);
    return NextResponse.json(
      { error: 'Failed to update trade status', details: error instanceof Error ? error.message : String(error) },
      { status: 500 }
    );
  }
}
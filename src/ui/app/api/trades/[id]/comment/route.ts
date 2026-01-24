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
    const { comment } = await request.json();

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
          comment: comment,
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
      message: 'Trade comment updated successfully'
    });

  } catch (error) {
    console.error('Error updating trade comment:', error);
    return NextResponse.json(
      { error: 'Failed to update trade comment', details: error instanceof Error ? error.message : String(error) },
      { status: 500 }
    );
  }
}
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
    const { ideal_risk_reward_ratio } = await request.json();

    if (!ObjectId.isValid(id)) {
      return NextResponse.json(
        { error: 'Invalid trade ID format' },
        { status: 400 }
      );
    }

    // Validate the ideal R:R ratio
    if (ideal_risk_reward_ratio !== undefined && (isNaN(ideal_risk_reward_ratio) || ideal_risk_reward_ratio <= 0)) {
      return NextResponse.json(
        { error: 'Ideal R:R ratio must be a positive number' },
        { status: 400 }
      );
    }

    const client = new MongoClient(MONGODB_URI);
    await client.connect();

    const db = client.db(DATABASE_NAME);
    const collection = db.collection('orders');

    const updateData: any = {
      last_updated: new Date().toISOString()
    };

    if (ideal_risk_reward_ratio !== undefined) {
      updateData.ideal_risk_reward_ratio = ideal_risk_reward_ratio;
    } else {
      // Remove the field if set to undefined
      updateData.$unset = { ideal_risk_reward_ratio: 1 };
    }

    const result = await collection.updateOne(
      { _id: new ObjectId(id) },
      { $set: updateData }
    );

    await client.close();

    if (result.matchedCount === 0) {
      return NextResponse.json(
        { error: 'Trade not found' },
        { status: 404 }
      );
    }

    return NextResponse.json({
      message: 'Ideal R:R updated successfully',
      ideal_risk_reward_ratio: ideal_risk_reward_ratio
    });

  } catch (error) {
    console.error('Error updating ideal R:R:', error);
    return NextResponse.json(
      { error: 'Failed to update ideal R:R' },
      { status: 500 }
    );
  }
}
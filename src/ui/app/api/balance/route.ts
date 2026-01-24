import { NextRequest, NextResponse } from 'next/server';
import crypto from 'crypto';
import axios from 'axios';

const BASE_URL = "https://api.coindcx.com";

export async function GET(request: NextRequest) {
  try {
    // Get API credentials from environment variables
    const key = process.env.COINDCX_API_KEY;
    const secret = process.env.COINDCX_API_SECRET;

    if (!key || !secret) {
      return NextResponse.json(
        { error: 'CoinDCX API credentials not configured. Please set COINDCX_API_KEY and COINDCX_API_SECRET in your .env.local file.' },
        { status: 500 }
      );
    }

    const timeStamp = Math.floor(Date.now());

    const body = {
      "timestamp": timeStamp,
      "stage": "all",
      "page": "1",
      "size": "10"
    };

    const payload = Buffer.from(JSON.stringify(body)).toString();
    const signature = crypto.createHmac('sha256', secret).update(payload).digest('hex');

    const response = await axios.get(`${BASE_URL}/exchange/v1/derivatives/futures/wallets`, {
      data: body,
      headers: {
        'X-AUTH-APIKEY': key,
        'X-AUTH-SIGNATURE': signature,
        'Content-Type': 'application/json'
      }
    });

    const data = response.data;

    // Find USDT balance from the response
    let usdtBalance = null;
    if (Array.isArray(data)) {
      const usdtWallet = data.find(wallet => wallet.currency_short_name === 'USDT');
      console.log("The ")
      if (usdtWallet) {
        usdtBalance = {
          id: usdtWallet.id,
          currency: usdtWallet.currency_short_name,
          balance: parseFloat(usdtWallet.balance) + parseFloat(usdtWallet.locked_balance),
          locked_balance: parseFloat(usdtWallet.locked_balance),
          available_balance: parseFloat(usdtWallet.balance) - parseFloat(usdtWallet.locked_balance),
          cross_order_margin: parseFloat(usdtWallet.cross_order_margin || 0),
          cross_user_margin: parseFloat(usdtWallet.cross_user_margin || 0)
        };
      }
    }

    if (!usdtBalance) {
      return NextResponse.json(
        { error: 'USDT balance not found' },
        { status: 404 }
      );
    }

    return NextResponse.json({
      success: true,
      balance: usdtBalance,
      timestamp: new Date().toISOString()
    });

  } catch (error: any) {
    console.error('Error fetching balance:', error);

    // Handle axios errors
    if (error.response) {
      // Server responded with error status
      const status = error.response.status;
      const statusText = error.response.statusText;
      const errorData = error.response.data;
      return NextResponse.json(
        { error: 'Failed to fetch balance', details: `CoinDCX API error: ${status} ${statusText} - ${JSON.stringify(errorData)}` },
        { status: 500 }
      );
    } else if (error.request) {
      // Request was made but no response received
      return NextResponse.json(
        { error: 'Failed to fetch balance', details: 'No response from CoinDCX API' },
        { status: 500 }
      );
    } else {
      // Something else happened
      return NextResponse.json(
        { error: 'Failed to fetch balance', details: error.message || String(error) },
        { status: 500 }
      );
    }
  }
}
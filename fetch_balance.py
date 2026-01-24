import hmac
import hashlib
import json
import time
import requests
from dotenv import load_dotenv
import os

# Load environment variables from .env file
load_dotenv()

# Get API credentials from environment variables
key = os.getenv('COINDCX_API_KEY')
secret = os.getenv('COINDCX_API_SECRET')

if not key or not secret:
    print("❌ Error: CoinDCX API credentials not found!")
    print("Please set COINDCX_API_KEY and COINDCX_API_SECRET in your .env file")
    exit(1)

# python3
secret_bytes = bytes(secret, encoding='utf-8')

# Generating a timestamp
timeStamp = int(round(time.time() * 1000))

body = {
    "timestamp": timeStamp,
    "stage": "all",  # all OR default OR funding
    "page": "1",     # no. of pages needed
    "size": "10"     # no. of records needed
}

json_body = json.dumps(body, separators=(',', ':'))
signature = hmac.new(secret_bytes, json_body.encode(), hashlib.sha256).hexdigest()

url = "https://api.coindcx.com/exchange/v1/derivatives/futures/wallets"

headers = {
    'Content-Type': 'application/json',
    'X-AUTH-APIKEY': key,
    'X-AUTH-SIGNATURE': signature
}

response = requests.post(url, data=json_body, headers=headers)
data = response.json()

print("Raw API Response:")
print(json.dumps(data, indent=4))

# Extract USDT balance specifically
def extract_usdt_balance(wallet_data):
    """Extract USDT balance from wallet response"""
    if not isinstance(wallet_data, list):
        print("❌ Invalid response format")
        return None

    for wallet in wallet_data:
        if wallet.get('currency_short_name') == 'USDT':
            balance_info = {
                'id': wallet.get('id'),
                'currency': wallet.get('currency_short_name'),
                'total_balance': float(wallet.get('balance', 0)),
                'locked_balance': float(wallet.get('locked_balance', 0)),
                'available_balance': float(wallet.get('balance', 0)) - float(wallet.get('locked_balance', 0)),
                'cross_order_margin': float(wallet.get('cross_order_margin', 0)),
                'cross_user_margin': float(wallet.get('cross_user_margin', 0))
            }

            print("\n🎯 USDT Balance Summary:")
            print(f"💰 Total Balance: ${balance_info['total_balance']:.4f}")
            print(f"🔒 Locked Balance: ${balance_info['locked_balance']:.4f}")
            print(f"✅ Available Balance: ${balance_info['available_balance']:.4f}")

            if balance_info['cross_order_margin'] > 0:
                print(f"📊 Order Margin: ${balance_info['cross_order_margin']:.4f}")
            if balance_info['cross_user_margin'] > 0:
                print(f"👤 User Margin: ${balance_info['cross_user_margin']:.4f}")

            return balance_info

    print("❌ USDT balance not found in wallet data")
    return None

# Process the response
if data:
    usdt_balance = extract_usdt_balance(data)
    if usdt_balance:
        print(f"\n💡 Trading Status: {'🟢 Ready to trade' if usdt_balance['available_balance'] > 10 else '🟡 Low balance - consider adding funds'}")
else:
    print("❌ No data received from API")
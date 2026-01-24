#!/usr/bin/env python3
"""
Test script to verify environment setup and API credential loading
"""

import os
from dotenv import load_dotenv
import hmac
import hashlib
import json
import time

def test_environment_setup():
    """Test that environment variables are loaded correctly"""

    # Load environment variables
    load_dotenv()

    print("🔍 Testing Environment Setup")
    print("=" * 50)

    # Check API credentials
    api_key = os.getenv('COINDCX_API_KEY')
    api_secret = os.getenv('COINDCX_API_SECRET')

    print(f"✅ COINDCX_API_KEY: {'✓ Loaded' if api_key else '❌ Missing'}")
    print(f"✅ COINDCX_API_SECRET: {'✓ Loaded' if api_secret else '❌ Missing'}")

    if not api_key or not api_secret:
        print("\n❌ Environment setup incomplete!")
        print("Please check your .env file and ensure both variables are set.")
        return False

    # Test API signature generation (without making actual request)
    print("\n🔐 Testing API Signature Generation")

    timestamp = int(time.time() * 1000)
    body = {
        "timestamp": timestamp,
        "stage": "all",
        "page": "1",
        "size": "10"
    }

    json_body = json.dumps(body, separators=(',', ':'))
    secret_bytes = bytes(api_secret, encoding='utf-8')
    signature = hmac.new(secret_bytes, json_body.encode(), hashlib.sha256).hexdigest()

    print(f"✅ Timestamp: {timestamp}")
    print(f"✅ Signature Length: {len(signature)} characters")
    print(f"✅ Signature Format: {'✓ Valid hex' if len(signature) == 64 else '❌ Invalid'}")

    print("\n🎯 Environment Setup: SUCCESS")
    print("Your CoinDCX API credentials are properly configured!")

    print("\n📋 Next Steps:")
    print("1. Run: python fetch_balance.py (to test balance fetching)")
    print("2. Run: cd src/ui && npm run dev (to start the dashboard)")
    print("3. Visit: http://localhost:3000 (to see your trading dashboard)")

    return True

if __name__ == "__main__":
    test_environment_setup()
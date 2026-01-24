# Environment Variables Setup

This project requires API credentials for CoinDCX integration. Follow these steps to set up your environment:

## 1. CoinDCX API Credentials

1. Go to [CoinDCX](https://coindcx.com/) and log into your account
2. Navigate to API settings in your account dashboard
3. Generate a new API key with the following permissions:
   - Reading: `Orders`, `Balances`
   - Trading: `Orders` (if you want to place trades)
4. Copy your API Key and Secret

## 2. Environment Variables

Create a `.env` file in the project root directory:

```bash
# CoinDCX API Credentials
COINDCX_API_KEY=your_actual_api_key_here
COINDCX_API_SECRET=your_actual_api_secret_here

# MongoDB Configuration (for the trading dashboard)
MONGODB_URI=mongodb://localhost:27017
DATABASE_NAME=smart_money_trading
```

## 3. For the UI Dashboard

Create a `.env.local` file in the `src/ui/` directory:

```bash
# CoinDCX API Credentials (same as above)
COINDCX_API_KEY=your_actual_api_key_here
COINDCX_API_SECRET=your_actual_api_secret_here

# MongoDB Configuration (same as above)
MONGODB_URI=mongodb://localhost:27017
DATABASE_NAME=smart_money_trading
```

## 4. Security Notes

- Never commit your `.env` files to version control
- Keep your API credentials secure
- Rotate your API keys regularly
- Use read-only permissions when possible

## 5. Testing

After setting up the environment variables, test the balance fetching:

```bash
# Test Python script
python fetch_balance.py

# Test UI dashboard
cd src/ui && npm run dev
```

The dashboard should now display your real-time USDT balance alongside the trading analytics.
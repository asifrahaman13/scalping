import json
import asyncio
import httpx
import yaml
from typing import List, Dict, Any, Union


async def fetch_symbol_data(client: httpx.AsyncClient, symbol: str) -> Dict[str, Any]:
    """Fetch market data for a single symbol asynchronously."""

    # Format the symbol for the API. The _USDT suffix is not needed for the API
    symbol = symbol.replace("USDT", "")
    url = f"https://api.coindcx.com/exchange/v1/derivatives/futures/data/instrument?pair=B-{symbol}_USDT&margin_currency_short_name=USDT"

    try:
        response = await client.get(url)
        if response.status_code == 200:
            data = response.json()
            print(f"✅ Fetched data for {symbol}")
            return {"symbol": symbol, "data": data}
        else:
            print(f"❌ Failed to fetch {symbol}: HTTP {response.status_code}")
            return {
                "symbol": symbol,
                "data": None,
                "error": f"HTTP {response.status_code}",
            }
    except Exception as e:
        print(f"❌ Error fetching {symbol}: {e}")
        return {"symbol": symbol, "data": None, "error": str(e)}


async def fetch_all_symbols(
    symbols: List[str],
) -> List[Union[Dict[str, Any], Exception]]:
    """Fetch market data for all symbols concurrently."""
    async with httpx.AsyncClient(
        timeout=30.0,
        limits=httpx.Limits(max_keepalive_connections=50, max_connections=50),
    ) as client:
        tasks = [fetch_symbol_data(client, symbol) for symbol in symbols]
        results = await asyncio.gather(*tasks, return_exceptions=True)
        return results  # pyright: ignore[reportReturnType]


async def main():
    """Main function to fetch all market data."""
    # Get all the symbols from the config.yaml file
    with open("config.yaml", "r") as f:
        config = yaml.safe_load(f)
        symbols = config["market"]["symbols"]

    print(f"🚀 Starting to fetch market data for {len(symbols)} symbols...")

    # Fetch all symbols concurrently
    raw_results = await fetch_all_symbols(symbols)

    # Process results
    result = []
    successful_fetches = 0

    for item in raw_results:
        if isinstance(item, Exception):
            print(f"⚠️  Exception during fetch: {item}")
            continue

        symbol = item["symbol"]
        data = item["data"]

        if data is not None:
            # Save individual symbol file
            with open(f"markets_details_{symbol}.json", "w") as f:
                json.dump(data, f, indent=2)

            # Add to combined result
            data["symbol"] = symbol
            result.append(data)
            successful_fetches += 1
        else:
            print(
                f"⚠️  Skipping {symbol} due to error: {item.get('error', 'Unknown error')}"
            )

    # Save combined result
    with open("markets_details.json", "w") as f:
        json.dump(result, f, indent=2)

    print(
        f"✅ Completed! Successfully fetched {successful_fetches}/{len(symbols)} symbols"
    )
    print("📁 Individual files saved as: markets_details_[SYMBOL].json")
    print("📄 Combined data saved to: markets_details.json")


if __name__ == "__main__":
    asyncio.run(main())

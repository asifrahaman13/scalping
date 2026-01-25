"""
Redis Key Generation - Core Component

Provides consistent Redis key generation across all services
for Smart Money Concept data storage.

Used by:
- Service A (Direction Analysis)
- Service B (Liquidation Zone Analysis)
- Service C (Execution)
- Validation Scripts
"""


def get_direction_key(symbol: str, key_prefix: str = "smc") -> str:
    """
    Generate Redis key for direction data.

    Args:
        symbol: Trading symbol (e.g., "BTCUSDT")
        key_prefix: Redis key prefix (default: "smc")

    Returns:
        Redis key string (e.g., "smc:direction:BTCUSDT")
    """
    return f"{key_prefix}:direction:{symbol}"


def get_liquidation_key(symbol: str, key_prefix: str = "smc") -> str:
    """
    Generate Redis key for liquidation zone data.

    Args:
        symbol: Trading symbol (e.g., "BTCUSDT")
        key_prefix: Redis key prefix (default: "smc")

    Returns:
        Redis key string (e.g., "smc:liquidation:BTCUSDT")
    """
    return f"{key_prefix}:liquidation:{symbol}"


def get_execution_key(symbol: str, key_prefix: str = "smc") -> str:
    """
    Generate Redis key for execution data.

    Args:
        symbol: Trading symbol (e.g., "BTCUSDT")
        key_prefix: Redis key prefix (default: "smc")

    Returns:
        Redis key string (e.g., "smc:execution:BTCUSDT")
    """
    return f"{key_prefix}:execution:{symbol}"

"""Trading strategies for the bot."""

from .aggressive_scalping import AggressiveScalpingStrategy
from .london_mean_reversion import FabianMeanReversionStrategy
from .new_york_fabian import NewYorkFabianStrategy

__all__ = [
    "AggressiveScalpingStrategy",
    "FabianMeanReversionStrategy",
    "NewYorkFabianStrategy",
]

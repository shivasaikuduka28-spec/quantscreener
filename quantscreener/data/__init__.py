from __future__ import annotations

from functools import lru_cache

from ..config import get_settings
from .base import MarketDataProvider


@lru_cache
def get_provider() -> MarketDataProvider:
    if get_settings().synthetic:
        from .synthetic import SyntheticProvider
        return SyntheticProvider()
    from .live import LiveProvider
    return LiveProvider()

"""Build the configured odds provider."""
from __future__ import annotations

from core.config import get_api_key
from providers.base import OddsProvider, ProviderError


def get_provider(cfg: dict, demo: bool = False) -> OddsProvider:
    if demo:
        from providers.demo import DemoProvider
        return DemoProvider()
    name = cfg["provider"].get("name", "the_odds_api")
    if name == "the_odds_api":
        from providers.the_odds_api import TheOddsAPIProvider
        return TheOddsAPIProvider(get_api_key(), cfg)
    # Register additional providers here, e.g.:
    # if name == "my_provider": return MyProvider(...)
    raise ProviderError(f"unknown provider: {name}")

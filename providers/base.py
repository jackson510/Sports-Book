"""Provider interface. Implement `OddsProvider` to plug in a different odds API."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone


@dataclass(frozen=True)
class OddsRecord:
    """One price for one outcome at one book: the normalized row every provider must emit."""
    game_id: str
    sport: str
    home_team: str
    away_team: str
    commence_time: datetime        # timezone-aware UTC
    book: str                      # stable key, e.g. "draftkings"
    book_title: str                # display name, e.g. "DraftKings"
    market: str                    # "h2h" | "spreads" | "totals"
    outcome: str                   # team name, "Over", "Under" (or "Draw")
    price: int                     # American odds
    point: float | None = None     # spread / total number; None for moneyline
    book_last_update: datetime | None = None


@dataclass
class QuotaInfo:
    remaining: int | None = None
    used: int | None = None
    last_cost: int = 0             # credits consumed by the request(s)


@dataclass
class FetchResult:
    sport: str
    records: list[OddsRecord] = field(default_factory=list)
    quota: QuotaInfo = field(default_factory=QuotaInfo)
    pulled_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    requests_made: int = 0

    @property
    def game_ids(self) -> set[str]:
        return {r.game_id for r in self.records}


class ProviderError(Exception):
    def __init__(self, message: str, status: int | None = None, retryable: bool = False):
        super().__init__(message)
        self.status = status
        self.retryable = retryable


class OddsProvider(ABC):
    name: str = "base"

    @abstractmethod
    def fetch_odds(
        self,
        sport: str,
        markets: list[str],
        commence_from: datetime | None = None,
        commence_to: datetime | None = None,
    ) -> FetchResult:
        """Fetch current odds for all upcoming games of `sport`.

        Implementations must drop games that have already kicked off and return
        prices as American odds.
        """

    def close(self) -> None:  # pragma: no cover - optional hook
        pass

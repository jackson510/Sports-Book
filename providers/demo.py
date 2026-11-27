"""Offline provider that replays saved sample JSON (no API credits used).

Sample files live in data/sample/<short>_snapshot_<n>.json as
{"captured_at": ISO, "data": [<The Odds API /odds body>]}. All timestamps are
shifted so the newest snapshot lines up with "now", which keeps games upcoming.
"""
from __future__ import annotations

import copy
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from core.config import PROJECT_ROOT
from providers.base import FetchResult, OddsProvider, QuotaInfo
from providers.the_odds_api import iso_shift, parse_events, parse_iso

SAMPLE_DIR = PROJECT_ROOT / "data" / "sample"
SHORT_NAMES = {"americanfootball_nfl": "nfl", "americanfootball_ncaaf": "ncaaf"}


class DemoProvider(OddsProvider):
    name = "demo"

    def __init__(self, sample_dir: Path | str = SAMPLE_DIR, now: datetime | None = None,
                 starting_quota: int = 20000):
        self.sample_dir = Path(sample_dir)
        self._now = now
        self._used = 0
        self._starting_quota = starting_quota

    def now(self) -> datetime:
        return self._now or datetime.now(timezone.utc)

    def _files(self, sport: str) -> list[Path]:
        short = SHORT_NAMES.get(sport, sport)
        files = sorted(self.sample_dir.glob(f"{short}_snapshot_*.json"),
                       key=lambda p: int(p.stem.rsplit("_", 1)[-1]))
        return files

    def _load(self, sport: str) -> list[tuple[datetime, list[dict]]]:
        out = []
        for f in self._files(sport):
            payload = json.loads(f.read_text())
            out.append((parse_iso(payload["captured_at"]), payload["data"]))
        return out

    def _shift(self, sport: str) -> timedelta:
        snaps = self._load(sport)
        if not snaps:
            return timedelta(0)
        return self.now() - snaps[-1][0]

    def _fake_quota(self, cost: int) -> QuotaInfo:
        self._used += cost
        return QuotaInfo(remaining=self._starting_quota - self._used, used=self._used, last_cost=cost)

    def history(self, sport: str, markets: list[str]) -> list[FetchResult]:
        """Every saved snapshot, oldest first, time-shifted. Used to seed the demo DB."""
        snaps = self._load(sport)
        if not snaps:
            return []
        shift = self.now() - snaps[-1][0]
        results = []
        for captured, data in snaps:
            pulled_at = captured + shift
            shifted = shift_events(data, shift)
            recs = parse_events(shifted, sport, now=pulled_at, markets=set(markets))
            results.append(FetchResult(sport=sport, records=recs, pulled_at=pulled_at, requests_made=0,
                                       quota=QuotaInfo(last_cost=0)))
        return results

    def fetch_odds(self, sport, markets, commence_from=None, commence_to=None) -> FetchResult:
        snaps = self._load(sport)
        now = self.now()
        if not snaps:
            return FetchResult(sport=sport, pulled_at=now, quota=self._fake_quota(0))
        captured, data = snaps[-1]
        shifted = shift_events(data, now - captured)
        recs = parse_events(shifted, sport, now=now, markets=set(markets))
        if commence_to:
            recs = [r for r in recs if r.commence_time <= commence_to]
        cost = len(markets) * 3  # mimic us + us2 + reference-book cost
        return FetchResult(sport=sport, records=recs, pulled_at=now, requests_made=2,
                           quota=self._fake_quota(cost))


def shift_events(data: list[dict], shift: timedelta) -> list[dict]:
    out = copy.deepcopy(data)
    for ev in out:
        ev["commence_time"] = iso_shift(ev["commence_time"], shift)
        for bm in ev.get("bookmakers", []):
            if bm.get("last_update"):
                bm["last_update"] = iso_shift(bm["last_update"], shift)
            for m in bm.get("markets", []):
                if m.get("last_update"):
                    m["last_update"] = iso_shift(m["last_update"], shift)
    return out

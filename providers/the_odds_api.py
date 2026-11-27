"""The Odds API (https://the-odds-api.com) v4 provider."""
from __future__ import annotations

import logging
from datetime import datetime, timezone

import requests

from providers.base import FetchResult, OddsProvider, OddsRecord, ProviderError, QuotaInfo
from providers.http import get_with_retry

log = logging.getLogger(__name__)


def parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def to_api_time(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def iso_shift(ts: str, shift) -> str:
    return to_api_time(parse_iso(ts) + shift)


def parse_events(data: list[dict], sport: str, now: datetime | None = None,
                 markets: set[str] | None = None) -> list[OddsRecord]:
    """Convert an /odds response body into OddsRecords, skipping games that have started."""
    now = now or datetime.now(timezone.utc)
    records: list[OddsRecord] = []
    for ev in data or []:
        commence = parse_iso(ev.get("commence_time"))
        if commence is None or commence <= now:
            continue  # already kicked off (or malformed)
        for bm in ev.get("bookmakers", []):
            bm_update = parse_iso(bm.get("last_update"))
            for mkt in bm.get("markets", []):
                mkey = mkt.get("key")
                if markets and mkey not in markets:
                    continue
                m_update = parse_iso(mkt.get("last_update")) or bm_update
                for oc in mkt.get("outcomes", []):
                    price = oc.get("price")
                    if price is None:
                        continue
                    try:
                        price_int = int(round(float(price)))
                    except (TypeError, ValueError):
                        continue
                    if -100 < price_int < 100:
                        continue  # not valid American odds
                    point = oc.get("point")
                    records.append(OddsRecord(
                        game_id=ev["id"],
                        sport=ev.get("sport_key", sport),
                        home_team=ev.get("home_team", ""),
                        away_team=ev.get("away_team", ""),
                        commence_time=commence,
                        book=bm["key"],
                        book_title=bm.get("title", bm["key"]),
                        market=mkey,
                        outcome=oc.get("name", ""),
                        price=price_int,
                        point=float(point) if point is not None else None,
                        book_last_update=m_update,
                    ))
    return records


def _int_header(headers, name: str) -> int | None:
    val = headers.get(name)
    if val is None:
        return None
    try:
        return int(float(val))
    except ValueError:
        return None


class TheOddsAPIProvider(OddsProvider):
    name = "the_odds_api"

    def __init__(self, api_key: str, cfg: dict, session: requests.Session | None = None, sleep=None):
        if not api_key:
            raise ProviderError("ODDS_API_KEY is not set. Copy .env.example to .env and add your key.")
        pcfg = cfg["provider"]
        self.api_key = api_key
        self.base_url = pcfg["base_url"].rstrip("/")
        self.regions = list(pcfg.get("regions") or ["us"])
        self.bookmakers = list(pcfg.get("bookmakers") or [])
        self.reference_bookmakers = list(pcfg.get("reference_bookmakers") or [])
        self.extra_bookmakers = list(pcfg.get("extra_bookmakers") or [])
        self.timeout = float(pcfg.get("timeout_seconds", 20))
        self.max_retries = int(pcfg.get("max_retries", 5))
        self.backoff_base = float(pcfg.get("backoff_base_seconds", 2))
        self.session = session or requests.Session()
        self._sleep_kw = {"sleep": sleep} if sleep else {}

    def _call(self, sport: str, params: dict) -> tuple[list[dict], QuotaInfo]:
        url = f"{self.base_url}/sports/{sport}/odds"
        full = {"apiKey": self.api_key, "oddsFormat": "american", "dateFormat": "iso", **params}
        resp = get_with_retry(self.session, url, full, timeout=self.timeout, max_retries=self.max_retries,
                              backoff_base=self.backoff_base, **self._sleep_kw)
        quota = QuotaInfo(
            remaining=_int_header(resp.headers, "x-requests-remaining"),
            used=_int_header(resp.headers, "x-requests-used"),
            last_cost=_int_header(resp.headers, "x-requests-last") or 0,
        )
        try:
            data = resp.json()
        except ValueError as exc:
            raise ProviderError(f"invalid JSON from provider: {exc}") from exc
        if not isinstance(data, list):
            raise ProviderError(f"unexpected response shape: {str(data)[:200]}")
        return data, quota

    def fetch_odds(self, sport, markets, commence_from=None, commence_to=None) -> FetchResult:
        now = datetime.now(timezone.utc)
        base = {"markets": ",".join(markets)}
        if commence_from:
            base["commenceTimeFrom"] = to_api_time(commence_from)
        if commence_to:
            base["commenceTimeTo"] = to_api_time(commence_to)

        calls: list[dict] = []
        if self.bookmakers:
            calls.append({**base, "bookmakers": ",".join(self.bookmakers)})
        else:
            calls.append({**base, "regions": ",".join(self.regions)})
        ref = list(dict.fromkeys(b for b in self.reference_bookmakers + self.extra_bookmakers
                                 if b not in self.bookmakers))
        if ref:
            calls.append({**base, "bookmakers": ",".join(ref)})

        result = FetchResult(sport=sport, pulled_at=now)
        seen: set[tuple] = set()
        for i, params in enumerate(calls):
            try:
                data, quota = self._call(sport, params)
            except ProviderError as exc:
                if i == 0:
                    raise
                # reference-book call failing shouldn't sink the whole pull
                log.warning("Reference bookmaker call failed for %s: %s", sport, exc)
                continue
            result.requests_made += 1
            result.quota.last_cost += quota.last_cost
            if quota.remaining is not None:
                result.quota.remaining = quota.remaining
            if quota.used is not None:
                result.quota.used = quota.used
            for rec in parse_events(data, sport, now=now, markets=set(markets)):
                key = (rec.game_id, rec.book, rec.market, rec.outcome, rec.point)
                if key not in seen:
                    seen.add(key)
                    result.records.append(rec)
        if result.records:
            returned = {r.book for r in result.records}
            for book in self.extra_bookmakers:
                if book not in returned:
                    log.info("%s: no %s prices returned for %s (the book may only offer player props here)",
                             sport, "/".join(markets), book)
        return result

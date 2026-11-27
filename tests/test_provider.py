from datetime import datetime, timedelta, timezone

import pytest
import requests

from core.config import DEFAULTS
from providers.base import ProviderError
from providers.demo import DemoProvider
from providers.http import backoff_delay, get_with_retry, mask_secrets
from providers.the_odds_api import TheOddsAPIProvider, parse_events

NOW = datetime(2026, 11, 27, 12, 0, tzinfo=timezone.utc)


def event(eid="g1", hours_ahead=5, books=None):
    t = (NOW + timedelta(hours=hours_ahead)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "id": eid, "sport_key": "americanfootball_nfl", "commence_time": t,
        "home_team": "Home", "away_team": "Away",
        "bookmakers": books if books is not None else [{
            "key": "draftkings", "title": "DraftKings", "last_update": "2026-11-27T11:55:00Z",
            "markets": [
                {"key": "h2h", "outcomes": [{"name": "Home", "price": -150}, {"name": "Away", "price": 130}]},
                {"key": "spreads", "outcomes": [{"name": "Home", "price": -110, "point": -3.5},
                                                {"name": "Away", "price": -110, "point": 3.5}]},
                {"key": "totals", "outcomes": [{"name": "Over", "price": -105, "point": 44.5},
                                               {"name": "Under", "price": -115, "point": 44.5}]},
            ]}],
    }


def test_parse_events_normalizes_rows():
    recs = parse_events([event()], "americanfootball_nfl", now=NOW)
    assert len(recs) == 6
    spread = [r for r in recs if r.market == "spreads" and r.outcome == "Away"][0]
    assert spread.point == 3.5 and spread.price == -110 and spread.book == "draftkings"
    ml = [r for r in recs if r.market == "h2h"][0]
    assert ml.point is None
    assert spread.commence_time.tzinfo is not None


def test_parse_events_skips_started_games():
    recs = parse_events([event("live", hours_ahead=-1), event("soon", hours_ahead=1)], "x", now=NOW)
    assert {r.game_id for r in recs} == {"soon"}


def test_parse_events_drops_invalid_prices():
    ev = event(books=[{"key": "b", "title": "B", "markets": [
        {"key": "h2h", "outcomes": [{"name": "Home", "price": 50}, {"name": "Away", "price": None},
                                    {"name": "X", "price": 120}]}]}])
    recs = parse_events([ev], "x", now=NOW)
    assert [r.outcome for r in recs] == ["X"]


class FakeResp:
    def __init__(self, status=200, body=None, headers=None):
        self.status_code = status
        self._body = body if body is not None else []
        self.headers = headers or {}
        self.text = str(self._body)

    def json(self):
        return self._body


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, params=None, timeout=None):
        self.calls.append((url, dict(params or {})))
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def test_retry_on_429_then_success():
    sleeps = []
    sess = FakeSession([FakeResp(429, headers={"Retry-After": "3"}), FakeResp(503), FakeResp(200, [1])])
    resp = get_with_retry(sess, "u", {}, max_retries=3, backoff_base=1, sleep=sleeps.append)
    assert resp.json() == [1]
    assert len(sess.calls) == 3
    assert sleeps[0] == 3.0          # Retry-After honoured
    assert 2.0 <= sleeps[1] <= 3.0   # 1 * 2**1 + jitter[0,1]


def test_retry_on_timeout_then_gives_up():
    sess = FakeSession([requests.Timeout("t")] * 3)
    with pytest.raises(ProviderError):
        get_with_retry(sess, "u", {}, max_retries=2, backoff_base=0.01, sleep=lambda s: None)
    assert len(sess.calls) == 3


def test_no_retry_on_401():
    sess = FakeSession([FakeResp(401, {"message": "bad key"})])
    with pytest.raises(ProviderError) as exc:
        get_with_retry(sess, "u", {}, max_retries=5, sleep=lambda s: None)
    assert exc.value.status == 401 and "ODDS_API_KEY" in str(exc.value)
    assert len(sess.calls) == 1


def test_backoff_grows_exponentially():
    assert backoff_delay(1, 2) < backoff_delay(4, 2)
    assert backoff_delay(10, 2) <= 120


def test_mask_secrets():
    assert mask_secrets("https://x/odds?apiKey=SECRET123&regions=us") == "https://x/odds?apiKey=***&regions=us"


def test_odds_api_provider_merges_calls_and_tracks_quota():
    future = datetime.now(timezone.utc) + timedelta(hours=5)
    ev = event()
    ev["commence_time"] = future.strftime("%Y-%m-%dT%H:%M:%SZ")
    pin = event(books=[{"key": "pinnacle", "title": "Pinnacle", "markets": [
        {"key": "h2h", "outcomes": [{"name": "Home", "price": -140}, {"name": "Away", "price": 128}]}]}])
    pin["commence_time"] = ev["commence_time"]
    sess = FakeSession([
        FakeResp(200, [ev], {"x-requests-remaining": "994", "x-requests-used": "6", "x-requests-last": "6"}),
        FakeResp(200, [pin], {"x-requests-remaining": "991", "x-requests-used": "9", "x-requests-last": "3"}),
    ])
    prov = TheOddsAPIProvider("KEY", DEFAULTS, session=sess)
    res = prov.fetch_odds("americanfootball_nfl", ["h2h", "spreads", "totals"])
    assert res.quota.remaining == 991 and res.quota.used == 9 and res.quota.last_cost == 9
    assert {r.book for r in res.records} == {"draftkings", "pinnacle"}
    first, second = sess.calls[0][1], sess.calls[1][1]
    assert first["regions"] == "us,us2" and "bookmakers" not in first
    assert second["bookmakers"] == "pinnacle,underdog"   # extra books ride along with the reference call
    assert first["oddsFormat"] == "american" and first["markets"] == "h2h,spreads,totals"


def test_odds_api_provider_requires_key():
    with pytest.raises(ProviderError):
        TheOddsAPIProvider("", DEFAULTS)


def test_demo_provider_shifts_to_now():
    now = datetime(2027, 1, 1, tzinfo=timezone.utc)
    prov = DemoProvider(now=now)
    res = prov.fetch_odds("americanfootball_nfl", ["h2h", "spreads", "totals"])
    assert res.records and all(r.commence_time > now for r in res.records)
    assert res.quota.remaining < 20000
    hist = prov.history("americanfootball_nfl", ["h2h", "spreads", "totals"])
    assert len(hist) >= 2 and hist[-1].pulled_at == now
    assert hist[0].pulled_at < hist[-1].pulled_at


def test_extra_bookmaker_without_game_lines_is_logged(caplog):
    future = (datetime.now(timezone.utc) + timedelta(hours=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    ev = event()
    ev["commence_time"] = future
    sess = FakeSession([FakeResp(200, [ev], {"x-requests-last": "6"}), FakeResp(200, [], {"x-requests-last": "3"})])
    prov = TheOddsAPIProvider("KEY", DEFAULTS, session=sess)
    with caplog.at_level("INFO"):
        res = prov.fetch_odds("americanfootball_nfl", ["h2h", "spreads", "totals"])
    assert res.quota.last_cost == 9          # Underdog adds no credits: same call as Pinnacle
    assert "underdog" in caplog.text and "player props" in caplog.text


def test_extra_bookmaker_with_game_lines_is_kept():
    future = (datetime.now(timezone.utc) + timedelta(hours=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    ev = event()
    ev["commence_time"] = future
    ud = event(books=[{"key": "underdog", "title": "Underdog", "markets": [
        {"key": "h2h", "outcomes": [{"name": "Home", "price": -145}, {"name": "Away", "price": 125}]}]}])
    ud["commence_time"] = future
    sess = FakeSession([FakeResp(200, [ev]), FakeResp(200, [ud])])
    res = TheOddsAPIProvider("KEY", DEFAULTS, session=sess).fetch_odds("americanfootball_nfl", ["h2h"])
    assert "underdog" in {r.book for r in res.records}

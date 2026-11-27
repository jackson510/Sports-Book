"""Regression tests: games that have already kicked off must never reach the analysis."""
from datetime import datetime, timedelta, timezone

from db import repository as repo
from db.database import get_engine
from providers.base import FetchResult, OddsRecord
from providers.the_odds_api import parse_events

NOW = datetime.now(timezone.utc)


def rec(gid, kick, pulled, price=-110):
    return OddsRecord(game_id=gid, sport="americanfootball_nfl", home_team="H", away_team="A", commence_time=kick,
                      book="dk", book_title="DK", market="h2h", outcome="H", price=price, point=None)


def save(engine, pulled, records):
    repo.save_fetch(engine, FetchResult(sport="americanfootball_nfl", records=records, pulled_at=pulled), "t")


def test_1_game_kicks_off_between_pulls(tmp_path):
    e = get_engine(f"sqlite:///{tmp_path}/a.db")
    save(e, NOW - timedelta(hours=2), [rec("g", NOW - timedelta(minutes=30), None)])
    assert repo.latest_odds(e, now=NOW).empty


def test_2_kickoff_moved_earlier(tmp_path):
    """Older pull said 8pm, newer pull says the game already started at 1pm (flexed / rescheduled)."""
    e = get_engine(f"sqlite:///{tmp_path}/b.db")
    save(e, NOW - timedelta(hours=6), [rec("g", NOW + timedelta(hours=5), None, price=-150)])
    save(e, NOW - timedelta(hours=2), [rec("g", NOW - timedelta(hours=1), None, price=-200)])
    got = repo.latest_odds(e, now=NOW)
    assert got.empty, f"started game leaked through with stale lines:\n{got[['game_id','commence_time','pulled_at','price']]}"


def test_3_api_event_already_started():
    ev = {"id": "x", "commence_time": (NOW - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ"),
          "home_team": "H", "away_team": "A", "bookmakers": [{"key": "dk", "markets": [
              {"key": "h2h", "outcomes": [{"name": "H", "price": -110}]}]}]}
    assert parse_events([ev], "s", now=NOW) == []


def test_4_offset_timestamp_formats():
    for ts in [(NOW - timedelta(minutes=5)).isoformat(), (NOW - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%S")]:
        ev = {"id": "x", "commence_time": ts, "home_team": "H", "away_team": "A", "bookmakers": [{"key": "dk",
              "markets": [{"key": "h2h", "outcomes": [{"name": "H", "price": -110}]}]}]}
        assert parse_events([ev], "s", now=NOW) == [], ts


def test_5_games_table_next_kickoffs_ignores_started(tmp_path):
    e = get_engine(f"sqlite:///{tmp_path}/c.db")
    save(e, NOW - timedelta(hours=6), [rec("g", NOW + timedelta(hours=5), None)])
    save(e, NOW - timedelta(hours=2), [rec("g", NOW - timedelta(hours=1), None)])
    assert repo.next_kickoffs(e, NOW) == {}


def test_6_game_vanishes_from_feed(tmp_path):
    """Kickoff moved earlier, game starts, API stops returning it: the stored 8pm kickoff is stale."""
    e = get_engine(f"sqlite:///{tmp_path}/d.db")
    save(e, NOW - timedelta(hours=6), [rec("g", NOW + timedelta(hours=5), None), rec("other", NOW + timedelta(hours=9), None)])
    save(e, NOW - timedelta(minutes=10), [rec("other", NOW + timedelta(hours=9), None)])   # latest pull: only "other"
    got = repo.latest_odds(e, now=NOW)
    assert set(got["game_id"]) == {"other"}, f"game missing from the latest pull still shown: {set(got['game_id'])}"

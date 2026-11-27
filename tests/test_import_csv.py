from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from scripts.import_odds_csv import load_file

NOW = datetime(2026, 11, 27, 20, 50, tzinfo=timezone.utc)


def write(tmp_path: Path, name: str, rows: list[str]) -> Path:
    p = tmp_path / name
    p.write_text("game_id,commence_time,away_team,home_team,book,market,name,point,price,updated\n" + "\n".join(rows))
    return p


def test_import_skips_games_under_way_and_keeps_upcoming(tmp_path):
    p = write(tmp_path, "odds_cfb_2026-11-27.csv", [
        # in progress: live price +297 must never be imported
        "live,2026-11-27T16:59:00Z,Miss St,Ole Miss,draftkings,spreads,Miss St,23.5,297,2026-11-27T20:24:37Z",
        "up,2026-11-28T17:00:00Z,Texas Tech,Utah,draftkings,h2h,Utah,,-150,2026-11-27T20:32:23Z",
        "up,2026-11-28T17:00:00Z,Texas Tech,Utah,fanduel,spreads,Texas Tech,3.5,-110,2026-11-27T20:32:23Z",
    ])
    res, stats = load_file(p, NOW)
    assert res.sport == "americanfootball_ncaaf"
    assert {r.game_id for r in res.records} == {"up"} and stats["skipped_started"] == 1
    assert res.pulled_at == datetime(2026, 11, 27, 20, 32, 23, tzinfo=timezone.utc)
    spread = [r for r in res.records if r.market == "spreads"][0]
    assert spread.point == 3.5 and spread.book_title == "FanDuel" and spread.outcome == "Texas Tech"
    ml = [r for r in res.records if r.market == "h2h"][0]
    assert ml.point is None and ml.price == -150


def test_import_needs_sport_in_name(tmp_path):
    p = write(tmp_path, "odds_nba_2026-11-27.csv", [])
    with pytest.raises(SystemExit):
        load_file(p, NOW)

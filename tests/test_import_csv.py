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


def test_import_keeps_pregame_lines_of_games_that_started_since(tmp_path):
    # pulled at 20:32 for a 21:00 kickoff; it's 20:50 "now" in another test, here much later: still kept
    p = write(tmp_path, "odds_nfl_2026-11-27T2032Z.csv.gz".replace(".gz", ""), [
        "g,2026-11-27T21:00:00Z,A,H,draftkings,h2h,H,,-150,2026-11-27T20:32:10Z",
    ])
    res, stats = load_file(p, NOW + timedelta(days=7))
    assert {r.game_id for r in res.records} == {"g"} and stats["skipped_started"] == 0


def test_line_log_is_change_only_and_keeps_played_games(tmp_path):
    import pandas as pd
    from core.config import DEFAULTS
    from db import repository as repo
    from db.database import get_engine
    from scripts.export_dashboard_data import line_log
    e = get_engine(f"sqlite:///{tmp_path}/l.db")
    rows = ["g,2026-11-29T18:00:00Z,A,H,draftkings,spreads,H,-3,-110,{t}", "g,2026-11-29T18:00:00Z,A,H,draftkings,spreads,A,3,-110,{t}"]
    for i, (t, line) in enumerate([("2026-11-27T20:00:00Z", -3), ("2026-11-27T21:00:00Z", -3), ("2026-11-27T22:00:00Z", -3.5)]):
        f = write(tmp_path, f"odds_nfl_{i}.csv", [r.format(t=t).replace(",-3,", f",{line},").replace(",3,", f",{-line:g},") for r in rows])
        res, _ = load_file(f, NOW)
        repo.save_fetch(e, res, "t")
    games, log = line_log(e, DEFAULTS, datetime(2026, 12, 5, tzinfo=timezone.utc))   # a week later: game played
    assert games.iloc[0]["status"] == "started" and games.iloc[0]["week"] == "Week of Nov 24" and games.iloc[0]["pulls"] == 3
    dk_home = log[(log.book == "draftkings") & (log.outcome == "H")]
    assert list(dk_home["point"]) == ["-3", "-3.5"]          # 3 pulls, 1 unchanged -> 2 rows (open, change)
    assert set(log["book"]) == {"draftkings", "consensus"}

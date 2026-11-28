"""Import odds CSVs saved by the sports-apis repo (export_data.py) into the app's database.

    python scripts/import_odds_csv.py path/to/odds_nfl_2026-11-27.csv path/to/odds_cfb_2026-11-27.csv
    python scripts/import_odds_csv.py path/to/sports-apis/data/odds_log      # a whole folder (.csv / .csv.gz)

Expected columns: game_id, commence_time, away_team, home_team, book, market, name, point, price, updated.
The sport comes from the file name (odds_nfl_* or odds_cfb_*/odds_ncaaf_*). Each file is stored as one
snapshot pulled at the newest `updated` time in it. Lines for games that had already kicked off when the
file was pulled are skipped (The Odds API keeps listing games in progress, with live prices); pregame lines
for games that have kicked off since are kept, so the line log covers every game week to week. Pulls already
in the database are skipped, so re-running an import is safe.
"""
from __future__ import annotations

import argparse
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pandas as pd  # noqa: E402

from core.config import load_config  # noqa: E402
from db import repository as repo  # noqa: E402
from db.database import get_engine  # noqa: E402
from providers.base import FetchResult, OddsRecord, QuotaInfo  # noqa: E402

SPORTS = {"nfl": "americanfootball_nfl", "cfb": "americanfootball_ncaaf", "ncaaf": "americanfootball_ncaaf"}
BOOK_TITLES = {"draftkings": "DraftKings", "fanduel": "FanDuel", "betmgm": "BetMGM", "williamhill_us": "Caesars",
               "espnbet": "ESPN BET", "betrivers": "BetRivers", "fanatics": "Fanatics", "pinnacle": "Pinnacle",
               "bovada": "Bovada", "underdog": "Underdog", "betonlineag": "BetOnline.ag", "mybookieag": "MyBookie.ag",
               "lowvig": "LowVig.ag", "ballybet": "Bally Bet", "hardrockbet": "Hard Rock Bet", "fliff": "Fliff",
               "hardrockbet_fl": "Hard Rock Bet (FL)", "hardrockbet_oh": "Hard Rock Bet (OH)",
               "betanysports": "BetAnySports", "betparx": "betPARX", "betus": "BetUS", "betwhale": "Betwhale",
               "rebet": "ReBet", "betanything": "BetAnything", "thescorebet": "theScore Bet"}
REQUIRED = {"game_id", "commence_time", "away_team", "home_team", "book", "market", "name", "price"}


def sport_from_name(path: Path) -> str:
    m = re.match(r"odds_([a-z]+)", path.name.lower())
    if not m or m.group(1) not in SPORTS:
        raise SystemExit(f"{path.name}: can't tell the sport from the name (expected odds_nfl_* or odds_cfb_*)")
    return SPORTS[m.group(1)]


def load_file(path: Path, now: datetime) -> tuple[FetchResult, dict]:
    sport = sport_from_name(path)
    df = pd.read_csv(path)
    missing = REQUIRED - set(df.columns)
    if missing:
        raise SystemExit(f"{path.name}: missing columns {sorted(missing)}")
    df["commence_time"] = pd.to_datetime(df["commence_time"], utc=True)
    df["updated"] = pd.to_datetime(df["updated"], utc=True) if "updated" in df.columns else pd.NaT
    pulled = df["updated"].max() if df["updated"].notna().any() else pd.Timestamp(now)
    started = df["commence_time"] <= pulled  # in-game prices at pull time; pregame lines are kept
    stats = {"file": path.name, "sport": sport, "pulled_at": pulled, "games": df["game_id"].nunique(),
             "skipped_started": df.loc[started, "game_id"].nunique()}
    df = df[~started]
    df = df[pd.to_numeric(df["price"], errors="coerce").abs() >= 100]   # drop anything that isn't American odds
    records = [OddsRecord(
        game_id=str(r.game_id), sport=sport, home_team=r.home_team, away_team=r.away_team,
        commence_time=r.commence_time.to_pydatetime(), book=r.book,
        book_title=BOOK_TITLES.get(r.book, str(r.book).replace("_", " ").title()),
        market=r.market, outcome=r.name, price=int(round(float(r.price))),
        point=None if pd.isna(r.point) else float(r.point),
        book_last_update=None if pd.isna(r.updated) else r.updated.to_pydatetime(),
    ) for r in df.itertuples(index=False)]
    stats["games_imported"] = len({r.game_id for r in records})
    stats["rows"] = len(records)
    stats["books"] = sorted({r.book for r in records})
    return FetchResult(sport=sport, records=records, pulled_at=pulled.to_pydatetime(),
                       quota=QuotaInfo(last_cost=0)), stats


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("files", nargs="+", type=Path, help="CSV files or folders of odds_*.csv / odds_*.csv.gz")
    args = ap.parse_args()
    paths: list[Path] = []
    for p in args.files:
        if p.is_dir():
            paths += sorted(list(p.glob("odds_*.csv")) + list(p.glob("odds_*.csv.gz")))
        else:
            paths.append(p)
    cfg = load_config()
    engine = get_engine(cfg["database"]["url"])
    now = datetime.now(timezone.utc)
    loaded = sorted((load_file(p, now) for p in paths), key=lambda rs: rs[0].pulled_at)  # oldest pull first
    have = repo.pulls_by_sport(engine)
    for result, stats in loaded:
        path = Path(stats["file"])
        if pd.Timestamp(result.pulled_at).floor("s") in have.get(result.sport, set()):
            print(f"{path.name}: already imported (pull of {stats['pulled_at']:%Y-%m-%d %H:%M} UTC), skipped")
            continue
        if not result.records:
            print(f"{path.name}: nothing to import ({stats['skipped_started']} game(s) were already under way)")
            continue
        repo.save_fetch(engine, result, "csv_import")
        print(f"{path.name}: imported {stats['rows']} lines for {stats['games_imported']} games "
              f"({', '.join(stats['books'])}), pulled {stats['pulled_at']:%Y-%m-%d %H:%M} UTC; "
              f"skipped {stats['skipped_started']} game(s) already under way")
    return 0


if __name__ == "__main__":
    sys.exit(main())

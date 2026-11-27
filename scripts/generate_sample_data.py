"""Generate deterministic sample snapshots in The Odds API /odds response format.

    python scripts/generate_sample_data.py

Writes data/sample/<sport>_snapshot_<n>.json. Each file is
{"captured_at": ISO, "data": [<exactly what /v4/sports/<sport>/odds returns>]}.
The demo provider time-shifts everything so the last snapshot is "now".

Planted scenarios (so the demo has something to find):
  * NFL game 1: spread moves -2.5 -> -3.5 (crosses key number 3), Fanatics stale at -2
  * NFL game 2: arbitrage on the moneyline (BetRivers dog too long, FanDuel fav too long)
  * NFL game 3: +EV total at Caesars, totals move 3 points
  * NCAAF game 1: +EV moneyline at ESPN BET, outlier spread at BetMGM
  * NCAAF game 2: arbitrage on the total across lines (Over 51.5 / Under 52.5 = middle)
"""
from __future__ import annotations

import json
import math
import random
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "data" / "sample"
CAPTURE_END = datetime(2026, 11, 27, 18, 0, tzinfo=timezone.utc)
SNAPSHOT_HOURS_AGO = [30, 24, 6, 1, 0]

BOOKS = [
    ("draftkings", "DraftKings", 0.045),
    ("fanduel", "FanDuel", 0.045),
    ("betmgm", "BetMGM", 0.05),
    ("williamhill_us", "Caesars", 0.05),
    ("espnbet", "ESPN BET", 0.048),
    ("betrivers", "BetRivers", 0.05),
    ("fanatics", "Fanatics", 0.048),
    ("bovada", "Bovada", 0.05),
    ("pinnacle", "Pinnacle", 0.022),
]

# (away, home, kickoff hours after CAPTURE_END, fair home spread per snapshot, fair total per snapshot)
NFL_GAMES = [
    ("Detroit Lions", "Green Bay Packers", 67, [-2.5, -2.5, -3.0, -3.5, -3.5], [48.5, 48.5, 48.0, 47.5, 47.5]),
    ("Kansas City Chiefs", "Buffalo Bills", 70, [-1.5, -1.5, -2.0, -2.0, -2.5], [51.5, 51.5, 51.0, 51.0, 51.0]),
    ("Dallas Cowboys", "Philadelphia Eagles", 71, [-6.5, -6.5, -6.5, -7.0, -7.0], [44.5, 45.0, 46.5, 47.5, 47.5]),
    ("Miami Dolphins", "New York Jets", 67, [2.5, 2.5, 2.0, 1.5, 1.5], [42.0, 42.0, 41.5, 41.5, 41.0]),
    ("Los Angeles Rams", "Seattle Seahawks", 74, [-1.0, -1.0, -1.5, -1.5, -1.5], [45.5, 45.5, 45.5, 46.0, 46.0]),
    ("Baltimore Ravens", "Cincinnati Bengals", 98, [3.0, 3.0, 3.0, 2.5, 2.5], [50.5, 50.5, 51.0, 51.5, 51.5]),
]

NCAAF_GAMES = [
    ("Michigan Wolverines", "Ohio State Buckeyes", 18, [-10.5, -10.5, -11.5, -12.0, -12.5], [44.5, 44.5, 44.0, 43.5, 43.5]),
    ("Auburn Tigers", "Alabama Crimson Tide", 19, [-13.5, -13.5, -13.0, -13.0, -13.0], [52.0, 52.0, 52.0, 52.0, 52.0]),
    ("Texas A&M Aggies", "Texas Longhorns", 22, [-5.5, -5.5, -6.0, -6.5, -6.5], [47.5, 47.5, 47.0, 47.0, 46.5]),
    ("Clemson Tigers", "South Carolina Gamecocks", 18, [2.5, 2.5, 1.5, 1.0, 1.0], [49.5, 49.5, 50.5, 51.0, 51.0]),
    ("Oregon State Beavers", "Oregon Ducks", 25, [-24.5, -24.5, -24.0, -24.0, -24.0], [55.5, 55.5, 55.5, 56.0, 56.0]),
    ("Kansas Jayhawks", "Kansas State Wildcats", 19, [-4.0, -4.0, -3.5, -3.0, -3.0], [57.5, 57.5, 58.0, 58.5, 58.5]),
    ("Florida State Seminoles", "Florida Gators", 22, [-7.5, -7.5, -7.0, -7.0, -6.5], [46.5, 46.5, 46.5, 46.0, 46.0]),
    ("Boise State Broncos", "Fresno State Bulldogs", 28, [6.5, 6.5, 6.0, 6.0, 5.5], [53.5, 53.5, 53.5, 54.0, 54.0]),
]

SD_MARGIN = {"americanfootball_nfl": 13.5, "americanfootball_ncaaf": 16.0}
SD_TOTAL = {"americanfootball_nfl": 10.0, "americanfootball_ncaaf": 12.0}


def phi(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def prob_to_american(p: float, step: int) -> int:
    d = 1 / p
    a = (d - 1) * 100 if d >= 2 else -100 / (d - 1)
    a = int(round(a / step) * step)
    if -100 < a < 100:
        a = 100 if a >= 0 else -100
    return a


def priced_pair(p_a: float, margin: float, step: int) -> tuple[int, int]:
    """Apply a multiplicative margin to fair probs (p_a, 1-p_a) and convert to American."""
    p_b = 1 - p_a
    scale = 1 + margin
    return prob_to_american(min(0.985, p_a * scale), step), prob_to_american(min(0.985, p_b * scale), step)


def round_half(x: float) -> float:
    return round(x * 2) / 2


def iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def build_game(sport, away, home, kick_h, spreads, totals, snap_idx, rng, overrides):
    captured = CAPTURE_END - timedelta(hours=SNAPSHOT_HOURS_AGO[snap_idx])
    commence = CAPTURE_END + timedelta(hours=kick_h)
    sd_m, sd_t = SD_MARGIN[sport], SD_TOTAL[sport]
    fair_spread, fair_total = spreads[snap_idx], totals[snap_idx]
    fair_margin = -fair_spread  # expected home margin
    p_home_win = phi(fair_margin / sd_m)
    game_id = uuid.uuid5(uuid.NAMESPACE_URL, f"{sport}:{away}@{home}").hex

    bookmakers = []
    for key, title, margin in BOOKS:
        step = 1 if key == "pinnacle" else 5
        # small per-book disagreement on numbers
        line_noise = rng.choice([0, 0, 0, 0, 0.5, -0.5]) if key != "pinnacle" else 0
        spread_line = round_half(fair_spread + line_noise)
        total_line = round_half(fair_total + (rng.choice([0, 0, 0, 0.5, -0.5]) if key != "pinnacle" else 0))
        ml_jitter = rng.uniform(-0.012, 0.012) if key != "pinnacle" else 0

        p_home_cover = phi((fair_margin + spread_line) / sd_m)
        p_over = phi((fair_total - total_line) / sd_t)

        ml_home, ml_away = priced_pair(min(0.97, max(0.03, p_home_win + ml_jitter)), margin, step)
        sp_home, sp_away = priced_pair(p_home_cover, margin, step)
        over, under = priced_pair(p_over, margin, step)

        book = {
            "h2h": {home: (ml_home, None), away: (ml_away, None)},
            "spreads": {home: (sp_home, spread_line), away: (sp_away, -spread_line)},
            "totals": {"Over": (over, total_line), "Under": (under, total_line)},
        }
        # planted scenarios
        for (o_key, o_snap, o_market, o_outcome), val in overrides.items():
            if o_key == key and (o_snap is None or o_snap == snap_idx) and o_market in book:
                if o_outcome in book[o_market] or o_outcome == "*":
                    if callable(val):
                        book[o_market] = val(book[o_market], home, away)
                    else:
                        book[o_market][o_outcome] = val

        stale = key == "fanatics" and overrides.get(("__stale_fanatics__", None, None, None))
        last_update = captured - timedelta(minutes=(180 if stale else rng.randint(1, 20)))
        markets = []
        for mkey in ("h2h", "spreads", "totals"):
            outcomes = []
            for name, (price, point) in book[mkey].items():
                oc = {"name": name, "price": price}
                if point is not None:
                    oc["point"] = point
                outcomes.append(oc)
            markets.append({"key": mkey, "last_update": iso(last_update), "outcomes": outcomes})
        bookmakers.append({"key": key, "title": title, "last_update": iso(last_update), "markets": markets})

    return {
        "id": game_id,
        "sport_key": sport,
        "sport_title": "NFL" if sport.endswith("nfl") else "NCAAF",
        "commence_time": iso(commence),
        "home_team": home,
        "away_team": away,
        "bookmakers": bookmakers,
    }


def scenario_overrides(sport: str, idx: int) -> dict:
    o: dict = {}
    if sport == "americanfootball_nfl":
        if idx == 0:
            # Fanatics stuck on the opening-ish number with an old timestamp -> outlier + stale
            o[("fanatics", None, "spreads", "*")] = lambda m, h, a: {h: (-110, -2.0), a: (-110, 2.0)}
            o[("__stale_fanatics__", None, None, None)] = True
        if idx == 1:
            # moneyline arb in the latest snapshot: dog long at BetRivers, fav long at FanDuel
            o[("betrivers", 4, "h2h", "Kansas City Chiefs")] = (+140, None)
            o[("fanduel", 4, "h2h", "Buffalo Bills")] = (-115, None)
        if idx == 2:
            # Caesars hanging Under 47.5 at +115 while the market is ~-110 -> +EV
            o[("williamhill_us", 4, "totals", "*")] = lambda m, h, a: {"Over": (-140, 47.5), "Under": (+115, 47.5)}
    else:
        if idx == 0:
            # ESPN BET slow to move the dog moneyline -> +EV on Michigan
            o[("espnbet", 4, "h2h", "Michigan Wolverines")] = (+420, None)
            # BetMGM outlier spread
            o[("betmgm", 4, "spreads", "*")] = lambda m, h, a: {h: (-110, -10.5), a: (-110, 10.5)}
        if idx == 1:
            # Over 51.5 +105 at DraftKings, Under 52.5 +105 at Bovada -> arb + middle on 52
            o[("draftkings", 4, "totals", "*")] = lambda m, h, a: {"Over": (+105, 51.5), "Under": (-130, 51.5)}
            o[("bovada", 4, "totals", "*")] = lambda m, h, a: {"Over": (-130, 52.5), "Under": (+105, 52.5)}
    return o


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for sport, games in (("americanfootball_nfl", NFL_GAMES), ("americanfootball_ncaaf", NCAAF_GAMES)):
        short = "nfl" if sport.endswith("nfl") else "ncaaf"
        for snap_idx, hours_ago in enumerate(SNAPSHOT_HOURS_AGO):
            rng = random.Random(f"{sport}-{snap_idx}")
            data = [
                build_game(sport, away, home, kick, sp, tot, snap_idx, rng, scenario_overrides(sport, gi))
                for gi, (away, home, kick, sp, tot) in enumerate(games)
            ]
            captured = CAPTURE_END - timedelta(hours=hours_ago)
            path = OUT / f"{short}_snapshot_{snap_idx}.json"
            path.write_text(json.dumps({"captured_at": iso(captured), "data": data}, separators=(",", ":")))
            print(f"wrote {path.relative_to(OUT.parent.parent)} ({len(data)} games)")


if __name__ == "__main__":
    main()

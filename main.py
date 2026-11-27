"""Sports-Book: NFL / NCAAF line shopping, +EV and arbitrage finder.

  python main.py                 # run the scheduler (hourly, on the hour)
  python main.py --once          # one fetch + analysis, then exit
  python main.py --demo --once   # same, using saved sample JSON (no API credits)
  python main.py --demo          # scheduler against sample data
  python main.py --set-interval 15   # change how often odds update (5/10/15/30/45/60/120/300 min)
"""
from __future__ import annotations

import argparse
import logging
import sys

import pandas as pd

from analysis.odds_math import format_american
from analysis.report import describe_bet
from core.config import enabled_sports, load_config, sport_label
from core.logging_setup import setup_logging
from db.database import get_engine
from providers.base import ProviderError
from providers.factory import get_provider

SPORT_ALIASES = {"nfl": "americanfootball_nfl", "ncaaf": "americanfootball_ncaaf", "cfb": "americanfootball_ncaaf"}


def parse_args(argv=None):
    p = argparse.ArgumentParser(description="NFL/NCAAF odds comparison, +EV and arbitrage finder")
    p.add_argument("--once", action="store_true", help="run a single fetch + analysis and exit")
    p.add_argument("--demo", action="store_true", help="use saved sample JSON instead of the live API (no credits)")
    p.add_argument("--config", default=None, help="path to config.yaml")
    p.add_argument("--sport", action="append", choices=sorted(SPORT_ALIASES),
                   help="limit to a sport (repeatable): nfl, ncaaf")
    p.add_argument("--quiet", action="store_true", help="don't print the console report with --once")
    p.add_argument("--set-interval", type=int, metavar="MINUTES",
                   help="change how often odds update, in minutes (5, 10, 15, 30, 45, 60, 120 or 300) and exit; "
                        "a running scheduler switches within a minute")
    return p.parse_args(argv)


def print_report(cfg, result) -> None:
    pd.set_option("display.width", 200)
    pd.set_option("display.max_colwidth", 120)
    print()
    for sport, res in result.analyses.items():
        name = sport_label(cfg, sport)
        s = res.summary()
        print(f"=== {name}: {s['games']} games, {s['books']} books ===")
        if not res.ev.empty:
            ev = res.ev.head(10)
            print(f"\n+EV bets (edge >= {cfg['analysis']['min_edge_pct']}%):")
            print(pd.DataFrame({
                "game": ev["away_team"] + " @ " + ev["home_team"],
                "bet": [describe_bet(m, o, p) for m, o, p in zip(ev["market"], ev["outcome"], ev["point"])],
                "book": ev["book_title"], "price": ev["price"].map(format_american),
                "fair": ev["fair_american"].map(format_american), "src": ev["fair_source"],
                "edge%": ev["edge_pct"], "EV/$100": ev["ev_per_100"],
            }).to_string(index=False))
        else:
            print("\n+EV bets: none above threshold")
        if not res.arbs.empty:
            print(f"\nArbitrage (bankroll ${cfg['analysis']['bankroll']}):")
            for r in res.arbs.itertuples(index=False):
                mid = " [middle]" if r.is_middle else ""
                print(f"  {r.profit_pct:.2f}%{mid} {r.away_team} @ {r.home_team} [{r.market}] -> {r.summary}")
        else:
            print("\nArbitrage: none")
        mv = res.movement
        if not mv.empty:
            big = mv[(mv["book"] == "consensus") & mv["is_big_move"]]
            if not big.empty:
                print("\nBig line moves (consensus):")
                seen = set()
                for r in big.itertuples(index=False):
                    k = (r.game_id, r.market)
                    if k in seen:
                        continue
                    seen.add(k)
                    print(f"  {r.away_team} @ {r.home_team} [{r.market}] {r.outcome}: "
                          f"{r.open_point if r.market != 'h2h' else format_american(r.open_price)} -> "
                          f"{r.cur_point if r.market != 'h2h' else format_american(r.cur_price)}  ({r.flags})")
        if not res.outliers.empty:
            print("\nOutliers / stale lines:")
            for r in res.outliers.itertuples(index=False):
                print(f"  {r.book_title}: {r.away_team} @ {r.home_team} [{r.market}] {r.outcome} -> {r.reason}")
        print()
    if result.quota:
        print(("WARNING: " if not result.quota.ok else "") + "Quota: " + result.quota.message)
    if result.errors:
        print("Errors:\n  " + "\n  ".join(result.errors))


def main(argv=None) -> int:
    args = parse_args(argv)
    cfg = load_config(args.config)
    setup_logging(cfg)
    log = logging.getLogger("main")

    if args.sport:
        wanted = {SPORT_ALIASES[s] for s in args.sport}
        for k in cfg["sports"]:
            cfg["sports"][k]["enabled"] = k in wanted

    db_url = cfg["database"]["demo_url" if args.demo else "url"]
    if args.set_interval is not None:
        from scheduler.settings import interval_label, save_interval
        try:
            minutes = save_interval(cfg, get_engine(db_url), args.set_interval)
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 2
        print(f"Odds will now update every {interval_label(minutes)}. A running scheduler switches within a minute.")
        return 0
    try:
        provider = get_provider(cfg, demo=args.demo)
    except ProviderError as exc:
        log.error("%s", exc)
        print(f"Error: {exc}\nTip: run with --demo to try it without an API key.", file=sys.stderr)
        return 2

    from scheduler.pipeline import run_cycle, seed_demo
    if args.demo:
        log.info("DEMO MODE: using sample data, database %s", db_url)
        seed_demo(cfg, db_url, provider)
    engine = get_engine(db_url)

    if args.once:
        result = run_cycle(cfg, engine, provider, trigger="demo" if args.demo else "manual")
        if not args.quiet:
            print_report(cfg, result)
        return 0 if result.status in ("ok", "partial") else 1

    from scheduler.runner import run_scheduler
    log.info("Sports: %s", ", ".join(sport_label(cfg, s) for s in enabled_sports(cfg)))
    run_scheduler(cfg, engine, provider)
    return 0


if __name__ == "__main__":
    sys.exit(main())

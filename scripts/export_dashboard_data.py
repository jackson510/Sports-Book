"""Export the latest analysis as CSV files for the hosted web dashboard.

    python scripts/export_dashboard_data.py --out exports/          # live DB (data/odds.db)
    python scripts/export_dashboard_data.py --demo --out exports/   # demo DB

Writes odds.csv, ev.csv, arb_legs.csv, history.csv, moves.csv, outliers.csv, signals.csv, games.csv,
line_log.csv and status.csv.
Replace the matching files in the web dashboard's Sources panel to update it.
Values are pre-formatted exactly as the page shows them.
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pandas as pd  # noqa: E402

from analysis.arbitrage import find_arbitrage  # noqa: E402
from analysis.best_lines import point_score  # noqa: E402
from analysis.conferences import conference_for  # noqa: E402
from analysis.fair import with_fair  # noqa: E402
from analysis.movement import add_consensus  # noqa: E402
from analysis.odds_math import american_to_decimal, format_american, format_point  # noqa: E402
from analysis.report import describe_bet, run_analysis  # noqa: E402
from core.config import enabled_sports, load_config, sport_label  # noqa: E402
from db import repository as repo  # noqa: E402
from db.database import get_engine  # noqa: E402
from scheduler.pipeline import bettable_books  # noqa: E402
from scheduler.quota import next_reset  # noqa: E402
from scheduler.settings import effective_interval  # noqa: E402


def iso(ts) -> str:
    return pd.Timestamp(ts).tz_convert("UTC").strftime("%Y-%m-%dT%H:%M:%SZ")


def opt_iso(ts) -> str:
    return "" if ts is None or pd.isna(ts) else iso(ts)


def cell(market: str, price, point) -> str:
    if market == "h2h":
        return format_american(price)
    return f"{format_point(point, signed=(market == 'spreads'))} ({format_american(price)})"


def line_txt(market: str, point) -> str:
    if point is None or pd.isna(point):
        return ""
    return format_point(point, signed=(market == "spreads"))


def week_start(kick: pd.Timestamp, tz: str) -> pd.Timestamp:
    """Football week, Tuesday to Monday (so Thursday-Monday NFL games share a week), in local time."""
    d = kick.tz_convert(tz).normalize().tz_localize(None)
    return d - pd.Timedelta(days=(d.weekday() - 1) % 7)


def line_log(engine, cfg, now) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Every game ever pulled, plus a change-only log of every line (and the consensus) over time.

    For each game/book/market/side the log keeps the opening snapshot, every snapshot where the number or the
    price changed, and the latest snapshot, so it stays small while keeping the full week-to-week history.
    """
    tz = cfg["dashboard"].get("timezone", "America/New_York")
    hist = repo.odds_history(engine)
    gcols = ["game_id", "sport", "game", "away", "home", "kickoff", "week_start", "week", "status", "away_conf",
             "home_conf", "first_pulled", "last_pulled", "pulls", "books"]
    lcols = ["sport", "game_id", "market", "outcome", "book", "book_title", "pulled_at", "point", "price",
             "implied_pct"]
    if hist.empty:
        return pd.DataFrame(columns=gcols), pd.DataFrame(columns=lcols)
    labels = {s: sport_label(cfg, s) for s in hist["sport"].unique()}
    # games: kickoff from each game's newest snapshot
    newest = hist.sort_values("pulled_at").groupby("game_id").tail(1).set_index("game_id")
    agg = hist.groupby("game_id").agg(first_pulled=("pulled_at", "min"), last_pulled=("pulled_at", "max"),
                                      pulls=("pulled_at", "nunique"), books=("book", "nunique"))
    games = []
    for gid, r in newest.iterrows():
        ws = week_start(r["commence_time"], tz)
        cfb = r["sport"].endswith("ncaaf")
        games.append({
            "game_id": gid, "sport": labels[r["sport"]], "game": f"{r['away_team']} @ {r['home_team']}",
            "away": r["away_team"], "home": r["home_team"], "kickoff": iso(r["commence_time"]),
            "week_start": ws.strftime("%Y-%m-%d"), "week": f"Week of {ws:%b} {ws.day}",
            "status": "upcoming" if r["commence_time"] > pd.Timestamp(now) else "started",
            "away_conf": (conference_for(r["away_team"]) or "") if cfb else "",
            "home_conf": (conference_for(r["home_team"]) or "") if cfb else "",
            "first_pulled": iso(agg.at[gid, "first_pulled"]), "last_pulled": iso(agg.at[gid, "last_pulled"]),
            "pulls": int(agg.at[gid, "pulls"]), "books": int(agg.at[gid, "books"]),
        })
    games_df = pd.DataFrame(games, columns=gcols).sort_values(["kickoff", "game"]).reset_index(drop=True)
    # change-only log, including the consensus pseudo-book
    h = add_consensus(hist).sort_values("pulled_at")
    key = ["game_id", "book", "market", "outcome"]
    prev_pt = h.groupby(key)["point"].shift()
    prev_px = h.groupby(key)["price"].shift()
    changed = (h["price"] != prev_px) | ~((h["point"] == prev_pt) | (h["point"].isna() & prev_pt.isna()))
    last = h.groupby(key).cumcount(ascending=False) == 0
    h = h[changed | last]
    log = pd.DataFrame({
        "sport": h["sport"].map(labels), "game_id": h["game_id"], "market": h["market"], "outcome": h["outcome"],
        "book": h["book"], "book_title": h["book_title"], "pulled_at": h["pulled_at"].map(iso),
        "point": h["point"].map(lambda p: "" if pd.isna(p) else f"{p:g}"), "price": h["price"].astype(int),
        "implied_pct": h["price"].map(lambda p: f"{100 / american_to_decimal(p):.2f}"),
    }, columns=lcols)
    return games_df, log.reset_index(drop=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--demo", action="store_true")
    ap.add_argument("--out", default="exports")
    args = ap.parse_args()
    cfg = load_config()
    engine = get_engine(cfg["database"]["demo_url" if args.demo else "url"])
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc)

    odds_rows, ev_rows, leg_rows, hist_rows, move_rows, out_rows, sig_rows = [], [], [], [], [], [], []
    for sport in enabled_sports(cfg):
        label = sport_label(cfg, sport)
        latest = repo.latest_odds(engine, sport=sport, now=now)
        if latest.empty:
            continue
        history = repo.odds_history(engine, game_ids=latest["game_id"].unique().tolist())
        res = run_analysis(latest, cfg, now, history=history, books=bettable_books(cfg, latest))
        fair = with_fair(res.latest, res.fair)
        bettable = set(bettable_books(cfg, latest) or latest["book"].unique())

        for r in fair.itertuples(index=False):
            odds_rows.append({
                "sport": label, "game_id": r.game_id, "kickoff": iso(r.commence_time),
                "game": f"{r.away_team} @ {r.home_team}", "away": r.away_team, "home": r.home_team,
                "away_conf": conference_for(r.away_team) or "" if sport.endswith("ncaaf") else "",
                "home_conf": conference_for(r.home_team) or "" if sport.endswith("ncaaf") else "",
                "market": r.market, "outcome": r.outcome, "book": r.book, "book_title": r.book_title,
                "bettable": "yes" if r.book in bettable else "no",
                "point": "" if pd.isna(r.point) else f"{r.point:g}", "price": int(r.price),
                "cell": cell(r.market, r.price, r.point),
                "score": round(point_score(r.market, r.outcome, 0.0 if pd.isna(r.point) else r.point), 2),
                "decimal": round(american_to_decimal(r.price), 4),
                "fair": "" if pd.isna(r.fair_american) else cell(r.market, r.fair_american, r.point),
                "pulled_at": iso(r.pulled_at), "book_updated": opt_iso(r.book_last_update),
                "fair_prob": "" if pd.isna(r.fair_prob) else round(float(r.fair_prob), 5),
            })

        for r in res.signals.itertuples(index=False):
            sig_rows.append({
                "sport": label, "game_id": r.game_id, "game": f"{r.away_team} @ {r.home_team}",
                "kickoff": iso(r.commence_time), "hours_to_kickoff": r.hours_to_kickoff,
                "market": r.market, "outcome": r.outcome, "bet": describe_bet(r.market, r.outcome, r.point),
                "book": r.book, "book_title": r.book_title, "price": format_american(r.price),
                "implied_pct": f"{r.implied_pct:.2f}", "fair_pct": f"{r.fair_pct:.2f}", "edge_pct": f"{r.edge_pct:.2f}",
                **{c: "" if pd.isna(getattr(r, c)) else f"{getattr(r, c):+.2f}"
                   for c in ("pressure_1h", "pressure_6h", "pressure_24h", "sharp_6h")},
                "signal": r.signal, "reason": r.reason, "pulled_at": opt_iso(r.pulled_at),
            })

        for r in res.ev.itertuples(index=False):
            ev_rows.append({
                "sport": label, "game_id": r.game_id, "kickoff": iso(r.commence_time),
                "game": f"{r.away_team} @ {r.home_team}", "bet": describe_bet(r.market, r.outcome, r.point),
                "book": r.book, "book_title": r.book_title, "price": format_american(r.price),
                "fair": format_american(r.fair_american), "fair_source": r.fair_source,
                "edge_pct": f"{r.edge_pct:.2f}", "ev_per_100": f"{r.ev_per_100:.2f}",
                "kelly_pct": f"{r.kelly_pct:.2f}", "suspicious": "yes" if r.suspicious else "no",
                "pulled_at": opt_iso(r.pulled_at), "book_updated": opt_iso(r.book_last_update),
            })

        near = float(cfg["analysis"].get("arbitrage", {}).get("near_miss_pct", 1.0))
        bet_df = res.latest[res.latest["book"].isin(bettable)]
        arbs = find_arbitrage(bet_df, bankroll=cfg["analysis"]["bankroll"], min_profit_pct=-near,
                              all_combinations=bool(cfg["analysis"].get("arbitrage", {}).get("all_combinations", True)))
        for n, a in enumerate(arbs.itertuples(index=False), start=1):
            arb_id = f"{label}-{n}"
            for i, lg in enumerate(a.legs):
                leg_rows.append({
                    "arb_id": arb_id, "sport": label, "game_id": a.game_id, "kickoff": iso(a.commence_time),
                    "game": f"{a.away_team} @ {a.home_team}", "market": a.market,
                    "profit_pct": f"{a.profit_pct:.2f}", "is_arb": "yes" if a.is_arb else "no",
                    "is_middle": "yes" if a.is_middle else "no",
                    "leg": i + 1, "book": lg["book"], "book_title": lg["book_title"],
                    "bet": describe_bet(a.market, lg["outcome"], lg["point"]),
                    "price": format_american(lg["price"]), "decimal": round(american_to_decimal(lg["price"]), 6),
                    "pulled_at": opt_iso(lg.get("pulled_at")), "book_updated": opt_iso(lg.get("book_last_update")),
                })

        h = add_consensus(history)
        for r in h.itertuples(index=False):
            hist_rows.append({
                "sport": label, "game_id": r.game_id, "game": f"{r.away_team} @ {r.home_team}",
                "kickoff": iso(r.commence_time), "market": r.market, "outcome": r.outcome, "book": r.book,
                "book_title": r.book_title, "pulled_at": iso(r.pulled_at),
                "point": "" if pd.isna(r.point) else f"{r.point:g}", "price": int(r.price),
                "implied_pct": f"{100 / american_to_decimal(r.price):.2f}",
            })

        mv = res.movement
        if not mv.empty:
            big = mv[(mv["book"] == "consensus") & mv["is_big_move"]].drop_duplicates(["game_id", "market"])
            for r in big.itertuples(index=False):
                move_rows.append({
                    "sport": label, "game_id": r.game_id, "game": f"{r.away_team} @ {r.home_team}",
                    "market": r.market, "side": r.outcome,
                    "open": cell(r.market, r.open_price, r.open_point),
                    "now": cell(r.market, r.cur_price, r.cur_point), "flags": r.flags,
                })

        for r in res.outliers.itertuples(index=False):
            out_rows.append({
                "sport": label, "game_id": r.game_id, "game": f"{r.away_team} @ {r.home_team}",
                "book": r.book, "book_title": r.book_title, "market": r.market,
                "line": cell(r.market, r.price, r.point) if r.market in ("h2h", "spreads", "totals") else "",
                "consensus": "" if r.consensus_point is None or pd.isna(r.consensus_point) else line_txt(
                    r.market, r.consensus_point),
                "reason": r.reason,
                "pulled_at": opt_iso(r.pulled_at), "book_updated": opt_iso(r.book_last_update),
            })

    if not args.demo and not odds_rows:
        print("No live odds in the database yet (run `python main.py --once` with ODDS_API_KEY set). "
              "Nothing exported.", file=sys.stderr)
        return 1

    def write(name, rows, id_prefix):
        df = pd.DataFrame(rows)
        df.insert(0, "id", [f"{id_prefix}{i + 1}" for i in range(len(df))])
        df.to_csv(out / name, index=False)
        print(f"{name}: {len(df)} rows")

    write("odds.csv", odds_rows, "o")
    write("ev.csv", ev_rows, "e")
    write("arb_legs.csv", leg_rows, "a")
    write("history.csv", hist_rows, "h")
    write("moves.csv", move_rows, "m")
    write("outliers.csv", out_rows, "x")
    write("signals.csv", sig_rows, "s")

    games_df, log_df = line_log(engine, cfg, now)
    games_df.to_csv(out / "games.csv", index=False)
    print(f"games.csv: {len(games_df)} rows")
    log_df.insert(0, "id", [f"l{i + 1}" for i in range(len(log_df))])
    log_df.to_csv(out / "line_log.csv", index=False)
    print(f"line_log.csv: {len(log_df)} rows")

    q = repo.latest_quota(engine) or {}
    last = repo.last_pull_time(engine)
    runs = repo.recent_runs(engine, limit=10)
    run_cost = 0
    if not runs.empty:
        full = runs[(runs["credits"] > 0) & (runs["trigger"] != "near_kickoff")]
        run_cost = int(full["credits"].iloc[0]) if not full.empty else int(runs["credits"].max())
    if not run_cost:
        run_cost = 9 * len(enabled_sports(cfg))
    pd.DataFrame([{
        "last_updated": iso(last) if last else "",
        "credits_remaining": q.get("remaining", ""), "credits_used": q.get("used", ""),
        "mode": "sample" if args.demo else "live",
        "interval_minutes": effective_interval(cfg, engine), "credits_per_update": run_cost,
        "quota_resets": next_reset(now, int(cfg["quota"]["reset_day_of_month"])).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }]).to_csv(out / "status.csv", index=False)
    print("status.csv: 1 row")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Flag books whose line is far from consensus (often stale lines) or that haven't updated recently."""
from __future__ import annotations

import pandas as pd

from analysis.fair import prepare

COLUMNS = ["game_id", "sport", "home_team", "away_team", "commence_time", "book", "book_title", "market",
           "outcome", "point", "price", "consensus_point", "consensus_prob_pct", "deviation", "reason",
           "pulled_at", "book_last_update"]


def find_outliers(df: pd.DataFrame, cfg_outliers: dict, min_books: int = 3) -> pd.DataFrame:
    if df.empty:
        return pd.DataFrame(columns=COLUMNS)
    d = prepare(df) if "dec" not in df.columns else df.copy()
    spread_thr = float(cfg_outliers.get("spread_points", 1.0))
    total_thr = float(cfg_outliers.get("total_points", 1.0))
    ml_thr = float(cfg_outliers.get("moneyline_prob_pct", 4.0)) / 100.0
    stale_min = cfg_outliers.get("stale_minutes")

    grp = d.groupby(["game_id", "market", "outcome"])
    d["consensus_point"] = grp["point"].transform("median")
    d["consensus_prob"] = grp["implied"].transform("median")
    d["n"] = grp["book"].transform("nunique")
    d = d[d["n"] >= min_books]

    rows = []
    for r in d.itertuples(index=False):
        reason, dev = None, 0.0
        if r.market == "spreads" and abs(r.point - r.consensus_point) >= spread_thr:
            dev = r.point - r.consensus_point
            reason = f"spread {dev:+g} pts vs consensus"
        elif r.market == "totals" and abs(r.point - r.consensus_point) >= total_thr:
            dev = r.point - r.consensus_point
            reason = f"total {dev:+g} pts vs consensus"
        elif r.market == "h2h" and abs(r.implied - r.consensus_prob) >= ml_thr:
            dev = (r.implied - r.consensus_prob) * 100
            reason = f"moneyline {dev:+.1f}% implied vs consensus"
        if reason:
            rows.append({**{c: getattr(r, c) for c in ("game_id", "sport", "home_team", "away_team",
                                                       "commence_time", "book", "book_title", "market",
                                                       "outcome", "point", "price", "consensus_point")},
                         "consensus_prob_pct": round(r.consensus_prob * 100, 2),
                         "deviation": round(dev, 2), "reason": reason,
                         "pulled_at": getattr(r, "pulled_at", None),
                         "book_last_update": getattr(r, "book_last_update", None)})
    out = pd.DataFrame(rows, columns=COLUMNS)
    if not out.empty:
        # both sides of a two-way market deviate together; keep the larger per book/market
        out["_abs"] = out["deviation"].abs()
        out = (out.sort_values("_abs", ascending=False)
               .drop_duplicates(["game_id", "market", "book"]).drop(columns="_abs"))

    if stale_min and "book_last_update" in d.columns:
        stale = d[d["book_last_update"].notna()]
        age = (stale["pulled_at"] - stale["book_last_update"]).dt.total_seconds() / 60
        stale = stale[age >= float(stale_min)].drop_duplicates(["game_id", "book"])
        stale_rows = [{
            "game_id": r.game_id, "sport": r.sport, "home_team": r.home_team, "away_team": r.away_team,
            "commence_time": r.commence_time, "book": r.book, "book_title": r.book_title, "market": "all",
            "outcome": "", "point": None, "price": None, "consensus_point": None, "consensus_prob_pct": None,
            "deviation": round((r.pulled_at - r.book_last_update).total_seconds() / 60),
            "reason": f"odds not updated for {int((r.pulled_at - r.book_last_update).total_seconds() // 60)} min",
            "pulled_at": r.pulled_at, "book_last_update": r.book_last_update,
        } for r in stale.itertuples(index=False)]
        if stale_rows:
            out = pd.concat([out, pd.DataFrame(stale_rows, columns=COLUMNS)], ignore_index=True)
    return out.reset_index(drop=True)

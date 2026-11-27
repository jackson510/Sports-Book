"""Best available line per game / market / side, compared with the market average."""
from __future__ import annotations

import numpy as np
import pandas as pd

from analysis.fair import prepare
from analysis.odds_math import probability_to_american

COLUMNS = ["game_id", "sport", "home_team", "away_team", "commence_time", "market", "outcome",
           "best_books", "best_price", "best_point", "avg_price", "avg_point", "point_vs_avg",
           "prob_vs_avg_pct", "payout_vs_avg_pct", "n_books"]


def point_score(market: str, outcome: str, point: float) -> float:
    """Higher is better for the bettor. Spreads: +3.5 > +3, -3 > -3.5. Over: lower; Under: higher."""
    if market == "spreads":
        return point
    if market == "totals":
        return -point if outcome == "Over" else point
    return 0.0


def best_lines(df: pd.DataFrame) -> pd.DataFrame:
    """For every (game, market, outcome) pick the best number first, then the best price."""
    if df.empty:
        return pd.DataFrame(columns=COLUMNS)
    d = prepare(df) if "dec" not in df.columns else df.copy()
    d["pscore"] = [point_score(m, o, p if not pd.isna(p) else 0.0)
                   for m, o, p in zip(d["market"], d["outcome"], d["point"])]
    rows = []
    for (gid, market, outcome), g in d.groupby(["game_id", "market", "outcome"], sort=False):
        g = g.sort_values(["pscore", "dec"], ascending=[False, False])
        top = g.iloc[0]
        ties = g[(g["pscore"] == top["pscore"]) & (np.isclose(g["dec"], top["dec"]))]
        avg_prob = g["implied"].mean()
        avg_point = g["point"].mean() if market != "h2h" else np.nan
        best_point = top["point"] if market != "h2h" else np.nan
        if market == "h2h":
            point_vs_avg = np.nan
        else:
            # positive = better than average for the bettor
            point_vs_avg = point_score(market, outcome, best_point) - point_score(market, outcome, avg_point)
        avg_dec = 1.0 / avg_prob
        rows.append({
            "game_id": gid, "sport": top["sport"], "home_team": top["home_team"], "away_team": top["away_team"],
            "commence_time": top["commence_time"], "market": market, "outcome": outcome,
            "best_books": ", ".join(ties["book_title"].tolist()),
            "best_price": int(top["price"]), "best_point": best_point,
            "avg_price": round(probability_to_american(avg_prob)) if 0 < avg_prob < 1 else np.nan,
            "avg_point": round(avg_point, 2) if not pd.isna(avg_point) else np.nan,
            "point_vs_avg": round(point_vs_avg, 2) if not pd.isna(point_vs_avg) else np.nan,
            "prob_vs_avg_pct": round((avg_prob - top["implied"]) * 100, 2),
            "payout_vs_avg_pct": round((top["dec"] / avg_dec - 1) * 100, 2),
            "n_books": int(g["book"].nunique()),
        })
    return pd.DataFrame(rows, columns=COLUMNS)


def best_flags(df: pd.DataFrame) -> pd.Series:
    """Boolean mask over df rows marking the best line(s) for each game/market/outcome (for highlighting)."""
    if df.empty:
        return pd.Series(dtype=bool)
    d = prepare(df) if "dec" not in df.columns else df.copy()
    d["pscore"] = [point_score(m, o, p if not pd.isna(p) else 0.0)
                   for m, o, p in zip(d["market"], d["outcome"], d["point"])]
    grp = d.groupby(["game_id", "market", "outcome"])
    best_ps = grp["pscore"].transform("max")
    at_best = d["pscore"] == best_ps
    best_dec = d["dec"].where(at_best).groupby([d["game_id"], d["market"], d["outcome"]]).transform("max")
    return pd.Series(at_best & np.isclose(d["dec"], best_dec), index=df.index)

"""+EV finder: book prices that beat the no-vig fair odds."""
from __future__ import annotations

import pandas as pd

from analysis.fair import with_fair

COLUMNS = ["game_id", "sport", "home_team", "away_team", "commence_time", "book", "book_title", "market",
           "outcome", "point", "price", "fair_prob", "fair_american", "fair_source", "n_books", "edge_pct",
           "ev_per_100", "kelly_pct", "suspicious", "pulled_at", "book_last_update"]


def find_ev(df: pd.DataFrame, fair: pd.DataFrame, min_edge_pct: float = 2.0, max_edge_pct: float = 25.0,
            exclude_books: list[str] | None = None, max_price: int | None = None) -> pd.DataFrame:
    """Return rows where edge = fair_prob * decimal - 1 >= min_edge, sorted by edge.

    EV per $100 equals edge * 100. Rows whose own book is the fair baseline are skipped.
    """
    if df.empty or fair.empty:
        return pd.DataFrame(columns=COLUMNS)
    d = with_fair(df, fair)
    d = d[d["fair_prob"].notna()]
    if max_price is not None:
        d = d[d["price"] <= max_price]  # big underdogs: no-vig fair odds overstate long shots
    if exclude_books:
        d = d[~d["book"].isin(exclude_books)]
    d = d[d["book"] != d["fair_source"]]
    if d.empty:
        return pd.DataFrame(columns=COLUMNS)
    d = d.assign(edge=d["fair_prob"] * d["dec"] - 1.0)
    d = d[d["edge"] * 100 >= min_edge_pct].copy()
    if d.empty:
        return pd.DataFrame(columns=COLUMNS)
    b = d["dec"] - 1.0
    d["edge_pct"] = (d["edge"] * 100).round(2)
    d["ev_per_100"] = (d["edge"] * 100).round(2)
    d["kelly_pct"] = ((b * d["fair_prob"] - (1 - d["fair_prob"])) / b * 100).clip(lower=0).round(2)
    d["suspicious"] = d["edge_pct"] > max_edge_pct
    d["fair_american"] = d["fair_american"].round(0)
    d["fair_prob"] = d["fair_prob"].round(4)
    for c in ("pulled_at", "book_last_update"):
        if c not in d.columns:
            d[c] = pd.NaT
    return d.sort_values("edge_pct", ascending=False)[COLUMNS].reset_index(drop=True)

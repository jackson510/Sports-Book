"""Implied probabilities and no-vig fair odds (Pinnacle baseline, consensus fallback).

Spreads/totals are only compared at the *same number*: fair probability for
"Team +3.5" comes from a de-vigged two-way market at exactly +3.5/-3.5.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from analysis.odds_math import american_to_decimal, remove_vig

KEY = ["game_id", "market", "outcome", "line"]


def prepare(df: pd.DataFrame) -> pd.DataFrame:
    """Add decimal odds, raw implied probability and a groupable `line` column."""
    out = df.copy()
    if out.empty:
        for c in ("dec", "implied", "line"):
            out[c] = pd.Series(dtype=float)
        return out
    out["dec"] = out["price"].map(american_to_decimal)
    out["implied"] = 1.0 / out["dec"]
    out["line"] = out["point"].fillna(0.0).round(2)
    return out


def complement(market: str, outcome: str, line: float, home: str, away: str) -> tuple[str, float] | None:
    """The opposing side of a two-way spread/total at the complementary number."""
    if market == "spreads":
        other = away if outcome == home else home if outcome == away else None
        return (other, round(-line, 2)) if other else None
    if market == "totals":
        if outcome == "Over":
            return ("Under", line)
        if outcome == "Under":
            return ("Over", line)
    return None


def book_novig(df: pd.DataFrame, method: str = "multiplicative") -> pd.DataFrame:
    """Each book's own de-vigged probability per row (NaN when the market is incomplete)."""
    out = prepare(df) if "dec" not in df.columns else df.copy()
    out["nv_prob"] = np.nan
    if out.empty:
        return out
    for (_, book, market), grp in out.groupby(["game_id", "book", "market"], sort=False):
        if market == "h2h":
            if len(grp) >= 2:
                out.loc[grp.index, "nv_prob"] = remove_vig(grp["price"].tolist(), method)
            continue
        home, away = grp["home_team"].iloc[0], grp["away_team"].iloc[0]
        lookup = {(r.outcome, r.line): idx for idx, r in grp.iterrows()}
        done: set = set()
        for idx, r in grp.iterrows():
            if idx in done:
                continue
            comp = complement(market, r.outcome, r.line, home, away)
            j = lookup.get(comp) if comp else None
            if j is None:
                continue
            fair = remove_vig([r.price, grp.at[j, "price"]], method)
            out.at[idx, "nv_prob"], out.at[j, "nv_prob"] = fair[0], fair[1]
            done.update({idx, j})
    return out


def fair_probabilities(df: pd.DataFrame, sharp_book: str | None = "pinnacle", min_books: int = 3,
                       method: str = "multiplicative") -> pd.DataFrame:
    """Fair probability per (game, market, outcome, line).

    Uses the sharp book's no-vig price when it offers that exact line, else the median
    of every book's no-vig probability at that line (needs >= min_books books).
    """
    cols = KEY + ["fair_prob", "fair_source", "n_books"]
    nv = book_novig(df, method)
    nv = nv.dropna(subset=["nv_prob"]) if not nv.empty else nv
    if nv.empty:
        return pd.DataFrame(columns=cols)

    cons = (nv.groupby(KEY, sort=False)["nv_prob"].agg(["median", "count"]).reset_index()
            .rename(columns={"median": "cons_prob", "count": "n_books"}))
    if sharp_book:
        sharp = nv[nv["book"] == sharp_book][KEY + ["nv_prob"]].rename(columns={"nv_prob": "sharp_prob"})
        cons = cons.merge(sharp, on=KEY, how="left")
    else:
        cons["sharp_prob"] = np.nan

    use_sharp = cons["sharp_prob"].notna()
    use_cons = ~use_sharp & (cons["n_books"] >= min_books)
    cons["fair_prob"] = np.where(use_sharp, cons["sharp_prob"], np.where(use_cons, cons["cons_prob"], np.nan))
    cons["fair_source"] = np.where(use_sharp, sharp_book or "", np.where(use_cons, "consensus", ""))
    cons = cons[cons["fair_prob"].notna()]
    return cons[cols].reset_index(drop=True)


def with_fair(df: pd.DataFrame, fair: pd.DataFrame) -> pd.DataFrame:
    """Attach fair prob + fair American odds to each row."""
    out = prepare(df) if "dec" not in df.columns else df.copy()
    if out.empty:
        for c in ("fair_prob", "fair_source", "n_books", "fair_american"):
            out[c] = pd.Series(dtype=float)
        return out
    out = out.merge(fair, on=KEY, how="left")
    out["fair_american"] = out["fair_prob"].map(_prob_to_american)
    return out


def _prob_to_american(p) -> float:
    if p is None or pd.isna(p) or not 0 < p < 1:
        return np.nan
    d = 1.0 / p
    return (d - 1) * 100 if d >= 2 else -100 / (d - 1)

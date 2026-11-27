"""Line movement since open and over rolling windows, with big-move / key-number flags."""
from __future__ import annotations

from datetime import datetime, timedelta

import numpy as np
import pandas as pd

from analysis.odds_math import american_to_decimal, probability_to_american

CONSENSUS = "consensus"
GROUP = ["game_id", "book", "market", "outcome"]


def consensus_point(points: pd.Series) -> float:
    """Most common number across books (ties -> closest to the median). NaN for moneylines."""
    pts = points.dropna()
    if pts.empty:
        return np.nan
    counts = pts.value_counts()
    top = counts[counts == counts.max()].index.to_numpy(dtype=float)
    med = float(pts.median())
    return float(top[np.argmin(np.abs(top - med))])


def add_consensus(history: pd.DataFrame) -> pd.DataFrame:
    """Append a 'consensus' pseudo-book per pull: most common number and median implied prob."""
    if history.empty:
        return history
    h = history[history["book"] != CONSENSUS].copy()
    h["implied"] = 1.0 / h["price"].map(american_to_decimal)
    keys = ["game_id", "sport", "home_team", "away_team", "commence_time", "market", "outcome", "pulled_at"]
    c = h.groupby(keys, sort=False).agg(point=("point", consensus_point),
                                        implied=("implied", "median")).reset_index()
    c["price"] = c["implied"].map(lambda p: int(round(probability_to_american(p))) if 0 < p < 1 else 100)
    c["book"], c["book_title"] = CONSENSUS, "Consensus"
    c["book_last_update"] = c["pulled_at"]
    c = c.drop(columns="implied")
    return pd.concat([history, c[history.columns]], ignore_index=True)


def crossed_key_numbers(old: float, new: float, keys: list[float]) -> list[float]:
    """Key numbers (either sign) touched or passed when a spread moves from old to new.

    -2.5 -> -3.5 crosses 3; -3 -> -3.5 leaves 3 (flagged); -3.5 -> -4 doesn't.
    """
    if old is None or new is None or pd.isna(old) or pd.isna(new) or old == new:
        return []
    lo, hi = min(old, new), max(old, new)
    hit = []
    for k in keys:
        for v in (k, -k):
            if lo <= v <= hi:
                hit.append(k)
                break
    return sorted(set(hit))


def line_movement(history: pd.DataFrame, now: datetime, cfg_movement: dict, sport_keys: dict | None = None,
                  include_consensus: bool = True) -> pd.DataFrame:
    """One row per (game, book, market, outcome) with open/current values and window changes."""
    windows = [int(w) for w in cfg_movement.get("windows_hours", [1, 6, 24])]
    if history.empty:
        return pd.DataFrame()
    h = add_consensus(history) if include_consensus else history.copy()
    h = h.sort_values("pulled_at")
    h["implied"] = 1.0 / h["price"].map(american_to_decimal)
    now_ts = pd.Timestamp(now)
    if now_ts.tzinfo is None:
        now_ts = now_ts.tz_localize("UTC")

    g = h.groupby(GROUP, sort=False)
    first = g.head(1).set_index(GROUP)
    last = g.tail(1).set_index(GROUP)
    out = last[["sport", "home_team", "away_team", "commence_time", "book_title", "pulled_at"]].copy()
    out["open_time"] = first["pulled_at"]
    out["open_point"], out["open_price"] = first["point"], first["price"]
    out["cur_point"], out["cur_price"] = last["point"], last["price"]
    out["chg_open_pts"] = (last["point"] - first["point"]).round(2)
    out["chg_open_prob"] = ((last["implied"] - first["implied"]) * 100).round(2)

    for w in windows:
        cutoff = now_ts - timedelta(hours=w)
        ref = h[h["pulled_at"] <= cutoff].groupby(GROUP, sort=False).tail(1).set_index(GROUP)
        ref = ref.reindex(out.index)
        out[f"chg_{w}h_pts"] = (out["cur_point"] - ref["point"]).round(2)
        out[f"chg_{w}h_prob"] = ((last["implied"] - ref["implied"]) * 100).round(2)

    out = out.reset_index()
    big_spread = float(cfg_movement.get("big_spread_move", 1.5))
    big_total = float(cfg_movement.get("big_total_move", 2.0))
    big_ml = float(cfg_movement.get("big_moneyline_prob_move_pct", 5.0))
    key_cfg = (sport_keys if sport_keys is not None else cfg_movement.get("key_numbers", {})) or {}

    flags = []
    for r in out.itertuples(index=False):
        f = []
        pts_changes = [getattr(r, "chg_open_pts")] + [getattr(r, f"chg_{w}h_pts") for w in windows]
        prob_changes = [getattr(r, "chg_open_prob")] + [getattr(r, f"chg_{w}h_prob") for w in windows]
        max_pts = np.nanmax(np.abs(pts_changes)) if not all(pd.isna(pts_changes)) else 0
        max_prob = np.nanmax(np.abs(prob_changes)) if not all(pd.isna(prob_changes)) else 0
        if r.market == "spreads" and max_pts >= big_spread:
            f.append(f"spread moved {max_pts:g} pts")
        if r.market == "totals" and max_pts >= big_total:
            f.append(f"total moved {max_pts:g} pts")
        if r.market == "h2h" and max_prob >= big_ml:
            f.append(f"moneyline moved {max_prob:.1f}% implied")
        if r.market == "spreads":
            crossed = crossed_key_numbers(r.open_point, r.cur_point, key_cfg.get(r.sport, []))
            if crossed:
                f.append("crossed key number " + "/".join(f"{k:g}" for k in crossed))
        flags.append("; ".join(f))
    out["flags"] = flags
    out["is_big_move"] = out["flags"] != ""
    return out


def series_for_chart(history: pd.DataFrame, game_id: str, market: str, outcome: str,
                     books: list[str] | None = None, include_consensus: bool = True) -> pd.DataFrame:
    """Time series of point & price for one side of one market (for the dashboard chart)."""
    h = history[(history["game_id"] == game_id) & (history["market"] == market)]
    if h.empty:
        return h
    if include_consensus:
        h = add_consensus(h)
    h = h[h["outcome"] == outcome]
    if books is not None:
        h = h[h["book"].isin(list(books) + ([CONSENSUS] if include_consensus else []))]
    h = h.copy()
    h["implied_pct"] = (100.0 / h["price"].map(american_to_decimal)).round(2)
    return h.sort_values("pulled_at")

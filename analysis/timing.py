"""Treat betting lines like stocks: when to buy a side, and when to cash out (hedge) a bet you hold.

Vocabulary
  price        the bet's implied probability at the best bettable book (what it costs you)
  fair value   the no-vig probability (Pinnacle, else consensus) at that same number
  discount     edge = fair_prob x decimal - 1 (a bet "trading below fair value")
  pressure     how much the market has moved *against* the side over a window, in implied-%
               points: positive = the side is getting more expensive (others are buying it).
               On spreads/totals a move in the number counts too, at `points_to_pct` per point.

All of this is pregame: games that have kicked off aren't tracked.
"""
from __future__ import annotations

from datetime import datetime

import numpy as np
import pandas as pd

from analysis.best_lines import point_score
from analysis.fair import complement, prepare, with_fair
from analysis.movement import CONSENSUS

SIGNAL_ORDER = {"BUY NOW": 0, "BUY": 1, "WATCH": 2, "AVOID": 3}

ENTRY_COLUMNS = ["game_id", "sport", "home_team", "away_team", "commence_time", "hours_to_kickoff", "market",
                 "outcome", "book", "book_title", "point", "price", "implied_pct", "fair_pct", "edge_pct",
                 "pressure_1h", "pressure_6h", "pressure_24h", "sharp_6h", "signal", "reason",
                 "pulled_at", "book_last_update"]


def timing_defaults(cfg: dict) -> dict:
    t = dict(cfg["analysis"].get("timing") or {})
    t.setdefault("min_edge_pct", cfg["analysis"].get("min_edge_pct", 2.0))
    t.setdefault("momentum_pct", 0.5)        # a move this big (implied-% pts) counts as a trend
    t.setdefault("points_to_pct", 3.0)       # one point of spread/total ~ this many implied-% pts
    t.setdefault("urgent_hours", 6.0)        # inside this window, don't wait for a better price
    t.setdefault("cashout_hours", 1.0)       # inside this window, take a lockable profit
    t.setdefault("watch_edge_pct", -1.5)     # within this of fair value and falling -> WATCH
    return t


def pressure_table(movement: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    """Consensus and sharp-book pressure per (game, market, outcome)."""
    cols = ["game_id", "market", "outcome", "pressure_1h", "pressure_6h", "pressure_24h", "sharp_6h"]
    if movement is None or movement.empty:
        return pd.DataFrame(columns=cols)
    t = timing_defaults(cfg)
    k = float(t["points_to_pct"])
    sharp = cfg["analysis"].get("sharp_book")
    m = movement.copy()

    def press(row, w):
        prob = row.get(f"chg_{w}h_prob")
        pts = row.get(f"chg_{w}h_pts")
        if prob is None or pd.isna(prob):
            return np.nan
        val = float(prob)
        if row["market"] != "h2h" and pts is not None and not pd.isna(pts):
            # number moving in the side's favour (score up) makes it cheaper -> negative pressure
            sign = 1.0 if row["market"] == "spreads" else (-1.0 if row["outcome"] == "Over" else 1.0)
            val -= sign * float(pts) * k
        return round(val, 2)

    for w in (1, 6, 24):
        if f"chg_{w}h_prob" in m.columns:
            m[f"pressure_{w}h"] = [press(r, w) for _, r in m.iterrows()]
        else:
            m[f"pressure_{w}h"] = np.nan
    cons = m[m["book"] == CONSENSUS][["game_id", "market", "outcome", "pressure_1h", "pressure_6h", "pressure_24h"]]
    sh = m[m["book"] == sharp][["game_id", "market", "outcome", "pressure_6h"]].rename(
        columns={"pressure_6h": "sharp_6h"})
    out = cons.merge(sh, on=["game_id", "market", "outcome"], how="left")
    return out[cols]


def _hours_to(kick, now: datetime) -> float:
    return round((pd.Timestamp(kick) - pd.Timestamp(now)).total_seconds() / 3600.0, 1)


def entry_signal(edge_pct: float, p6: float, sharp6: float, hours: float, t: dict) -> tuple[str, str]:
    """Pure decision rule for one side (all inputs in percent / hours)."""
    mom = float(t["momentum_pct"])
    p6 = 0.0 if p6 is None or pd.isna(p6) else p6
    sharp6 = 0.0 if sharp6 is None or pd.isna(sharp6) else sharp6
    rising = p6 >= mom or sharp6 >= mom
    falling = p6 <= -mom and sharp6 < mom
    if edge_pct >= t["min_edge_pct"]:
        if hours <= t["urgent_hours"]:
            return "BUY NOW", f"{edge_pct:.1f}% below fair value and kickoff is in {hours:.0f}h"
        if rising:
            who = "the sharp book" if sharp6 >= mom and p6 < mom else "the market"
            return "BUY NOW", f"{edge_pct:.1f}% below fair value and {who} is moving toward this side (price rising)"
        if falling:
            return "BUY", f"{edge_pct:.1f}% below fair value; price still drifting lower, but waiting risks the edge"
        return "BUY", f"{edge_pct:.1f}% below fair value; price is steady, no rush"
    if edge_pct >= t["watch_edge_pct"] and falling and hours > t["urgent_hours"]:
        return "WATCH", f"near fair value ({edge_pct:+.1f}%) and the price is falling; could become a buy"
    if edge_pct >= 0:
        return "AVOID", f"only {edge_pct:.1f}% below fair value, under your {t['min_edge_pct']:g}% threshold"
    return "AVOID", f"priced {abs(edge_pct):.1f}% above fair value"


def entry_signals(latest: pd.DataFrame, fair: pd.DataFrame, movement: pd.DataFrame, cfg: dict, now: datetime,
                  books: list[str] | None = None) -> pd.DataFrame:
    """One row per (game, market, side): the best bettable price, its discount to fair value, trend, signal."""
    if latest.empty or fair.empty:
        return pd.DataFrame(columns=ENTRY_COLUMNS)
    t = timing_defaults(cfg)
    d = with_fair(prepare(latest) if "dec" not in latest.columns else latest, fair)
    d = d[d["fair_prob"].notna()]
    sharp = cfg["analysis"].get("sharp_book")
    d = d[d["book"] != sharp]
    cap = cfg["analysis"].get("max_underdog_price")
    if cap is not None:
        d = d[d["price"] <= cap]  # big underdogs aren't scored (fair odds overstate long shots)
    if books is not None:
        d = d[d["book"].isin(books)]
    if d.empty:
        return pd.DataFrame(columns=ENTRY_COLUMNS)
    d = d.assign(edge=d["fair_prob"] * d["dec"] - 1.0)
    best = d.sort_values("edge", ascending=False).drop_duplicates(["game_id", "market", "outcome"])
    best = best.merge(pressure_table(movement, cfg), on=["game_id", "market", "outcome"], how="left")
    rows = []
    for r in best.itertuples(index=False):
        hours = _hours_to(r.commence_time, now)
        edge_pct = round(r.edge * 100, 2)
        signal, reason = entry_signal(edge_pct, r.pressure_6h, r.sharp_6h, hours, t)
        rows.append({
            "game_id": r.game_id, "sport": r.sport, "home_team": r.home_team, "away_team": r.away_team,
            "commence_time": r.commence_time, "hours_to_kickoff": hours, "market": r.market, "outcome": r.outcome,
            "book": r.book, "book_title": r.book_title, "point": r.point, "price": int(r.price),
            "implied_pct": round(r.implied * 100, 2), "fair_pct": round(r.fair_prob * 100, 2), "edge_pct": edge_pct,
            "pressure_1h": r.pressure_1h, "pressure_6h": r.pressure_6h, "pressure_24h": r.pressure_24h,
            "sharp_6h": r.sharp_6h, "signal": signal, "reason": reason,
            "pulled_at": getattr(r, "pulled_at", None), "book_last_update": getattr(r, "book_last_update", None),
        })
    out = pd.DataFrame(rows, columns=ENTRY_COLUMNS)
    out["_o"] = out["signal"].map(SIGNAL_ORDER)
    return out.sort_values(["_o", "edge_pct"], ascending=[True, False]).drop(columns="_o").reset_index(drop=True)


# ---------- positions (bets you already hold) ----------

def _fair_at(fair: pd.DataFrame, game_id: str, market: str, outcome: str, point, k: float) -> tuple[float, bool]:
    """Fair probability for a side at the bet's number; nearest number adjusted by k%/pt if not offered."""
    f = fair[(fair["game_id"] == game_id) & (fair["market"] == market) & (fair["outcome"] == outcome)]
    if f.empty:
        return np.nan, False
    if market == "h2h":
        return float(f["fair_prob"].iloc[0]), True
    line = round(float(point), 2)
    exact = f[np.isclose(f["line"], line)]
    if not exact.empty:
        return float(exact["fair_prob"].iloc[0]), True
    near = f.iloc[(f["line"] - line).abs().argsort()].iloc[0]
    diff = point_score(market, outcome, line) - point_score(market, outcome, float(near["line"]))
    return float(np.clip(near["fair_prob"] + diff * k / 100.0, 0.01, 0.99)), False


def _best_hedge(latest: pd.DataFrame, pos: dict, books: list[str] | None):
    """Best-priced opposite side that covers the bet (any number at least as generous)."""
    g = latest[(latest["game_id"] == pos["game_id"]) & (latest["market"] == pos["market"])]
    if books is not None:
        g = g[g["book"].isin(books)]
    if g.empty:
        return None
    home, away = g["home_team"].iloc[0], g["away_team"].iloc[0]
    m, side = pos["market"], pos["outcome"]
    if m == "h2h":
        opp = g[g["outcome"] != side]
        if opp["outcome"].nunique() != 1:
            return None  # 3-way markets can't be hedged with one bet
    else:
        comp = complement(m, side, round(float(pos["point"]), 2), home, away)
        if comp is None:
            return None
        opp = g[g["outcome"] == comp[0]]
        if m == "spreads":
            opp = opp[opp["point"] >= -float(pos["point"])]
        elif side == "Over":
            opp = opp[opp["point"] >= float(pos["point"])]
        else:
            opp = opp[opp["point"] <= float(pos["point"])]
    if opp.empty:
        return None
    return opp.sort_values("dec", ascending=False).iloc[0]


def position_status(pos: dict, latest: pd.DataFrame, fair: pd.DataFrame, movement: pd.DataFrame, cfg: dict,
                    now: datetime, books: list[str] | None = None) -> dict:
    """Value a bet you hold like a stock position and say whether to hold or cash out (hedge).

    pos: game_id, market, outcome, point (None for moneyline), price (American), stake.
    """
    from analysis.odds_math import american_to_decimal

    t = timing_defaults(cfg)
    d = prepare(latest) if "dec" not in latest.columns else latest
    stake, dec = float(pos["stake"]), american_to_decimal(pos["price"])
    out = {**pos, "entry_decimal": round(dec, 4), "payout": round(stake * dec, 2)}
    game = d[d["game_id"] == pos["game_id"]]
    if game.empty:
        return {**out, "signal": "SETTLING", "reason": "game has kicked off or is no longer listed; no pregame prices"}
    hours = _hours_to(game["commence_time"].iloc[0], now)
    p, exact = _fair_at(fair, pos["game_id"], pos["market"], pos["outcome"], pos.get("point"), t["points_to_pct"])
    press = pressure_table(movement, cfg)
    pr = press[(press["game_id"] == pos["game_id"]) & (press["market"] == pos["market"])
               & (press["outcome"] == pos["outcome"])]
    p1 = float(pr["pressure_1h"].iloc[0]) if not pr.empty and pd.notna(pr["pressure_1h"].iloc[0]) else 0.0
    p6 = float(pr["pressure_6h"].iloc[0]) if not pr.empty and pd.notna(pr["pressure_6h"].iloc[0]) else 0.0
    out.update({"hours_to_kickoff": hours, "fair_pct": None if pd.isna(p) else round(p * 100, 2),
                "fair_exact": exact, "pressure_1h": p1, "pressure_6h": p6})
    if not pd.isna(p):
        value = stake * dec * p
        out.update({"value_now": round(value, 2), "ev_now": round(value - stake, 2),
                    "clv_pct": round((dec * p - 1) * 100, 2)})
    hedge = _best_hedge(d, pos, books)
    if hedge is not None:
        h_stake = stake * dec / float(hedge["dec"])
        locked = stake * dec - stake - h_stake
        out.update({"hedge_book": hedge["book_title"], "hedge_outcome": hedge["outcome"],
                    "hedge_point": None if pd.isna(hedge["point"]) else float(hedge["point"]),
                    "hedge_price": int(hedge["price"]), "hedge_stake": round(h_stake, 2),
                    "locked_profit": round(locked, 2)})
    locked = out.get("locked_profit")
    ev_now = out.get("ev_now")
    mom = float(t["momentum_pct"])
    reversing = p1 <= -mom or p6 <= -mom  # your side getting cheaper again = your ticket losing value
    if locked is not None and locked > 0:
        if hours <= t["cashout_hours"]:
            sig, why = "CASH OUT", f"you can lock ${locked:.2f} and kickoff is in {hours:.1f}h"
        elif reversing:
            sig, why = "CASH OUT", f"you can lock ${locked:.2f} and the line has started moving back against you"
        else:
            sig, why = "HOLD", (f"you could lock ${locked:.2f} now, but the line is still moving your way; "
                                f"holding keeps the bigger expected value")
    elif ev_now is not None and ev_now >= 0:
        sig, why = "HOLD", f"your ticket is worth ${ev_now:+.2f} more than you paid at today's fair odds"
    elif ev_now is not None:
        lock_txt = f"; hedging now would lock in ${locked:.2f}" if locked is not None else ""
        sig, why = "HOLD (UNDERWATER)", (f"the line moved against you (ticket worth ${ev_now:+.2f} at fair odds)"
                                         f"{lock_txt}. Cashing out usually costs extra vig, so most bettors hold")
    else:
        sig, why = "HOLD", "no fair price available for this number yet"
    if not exact and ev_now is not None:
        why += " (fair value estimated from the nearest number offered)"
    out.update({"signal": sig, "reason": why})
    return out

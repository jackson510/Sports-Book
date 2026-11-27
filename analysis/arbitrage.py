"""Arbitrage finder across books.

Moneyline: best price on every outcome. Spreads/totals: any pair of opposite sides whose
numbers together cover every result (e.g. Away +3.5 with Home -3, or Over 44.5 with
Under 45.5). When the numbers differ there is also a "middle" where both legs can win.
"""
from __future__ import annotations

import pandas as pd

from analysis.fair import prepare
from analysis.odds_math import arbitrage

COLUMNS = ["game_id", "sport", "home_team", "away_team", "commence_time", "market", "legs", "total_implied",
           "profit_pct", "guaranteed_profit", "bankroll", "is_middle", "summary"]


def _leg(r, stake: float, payout: float) -> dict:
    return {"book": r["book"], "book_title": r["book_title"], "outcome": r["outcome"],
            "point": None if pd.isna(r["point"]) else float(r["point"]), "price": int(r["price"]),
            "stake": round(stake, 2), "payout": round(payout, 2)}


def _covers(market: str, a, b, home: str) -> bool:
    """Do legs a and b (opposite sides) cover every final score?"""
    if market == "spreads":
        # home line h, away line w: covered when w >= -h (e.g. home -3 & away +3 / +3.5)
        h, w = (a, b) if a["outcome"] == home else (b, a)
        return w["point"] >= -h["point"]
    if market == "totals":
        o, u = (a, b) if a["outcome"] == "Over" else (b, a)
        return o["point"] <= u["point"]
    return False


def find_arbitrage(df: pd.DataFrame, bankroll: float = 1000.0, min_profit_pct: float = 0.0) -> pd.DataFrame:
    if df.empty:
        return pd.DataFrame(columns=COLUMNS)
    d = prepare(df) if "dec" not in df.columns else df.copy()
    rows = []
    for (gid, market), g in d.groupby(["game_id", "market"], sort=False):
        home, away = g["home_team"].iloc[0], g["away_team"].iloc[0]
        best = None  # (total_implied, [row, row, ...])
        if market == "h2h":
            legs = [grp.sort_values("dec", ascending=False).iloc[0] for _, grp in g.groupby("outcome")]
            if len(legs) >= 2 and len({lg["book"] for lg in legs}) >= 2:
                best = (sum(lg["implied"] for lg in legs), legs)
        else:
            sides = ([home, away] if market == "spreads" else ["Over", "Under"])
            side_a = g[g["outcome"] == sides[0]]
            side_b = g[g["outcome"] == sides[1]]
            for _, a in side_a.iterrows():
                for _, b in side_b.iterrows():
                    if a["book"] == b["book"] or not _covers(market, a, b, home):
                        continue
                    tot = a["implied"] + b["implied"]
                    if best is None or tot < best[0]:
                        best = (tot, [a, b])
        if best is None:
            continue
        res = arbitrage([lg["price"] for lg in best[1]], bankroll=bankroll)
        if not res.is_arb or res.profit_pct * 100 < min_profit_pct:
            continue
        legs = [_leg(lg, s, p) for lg, s, p in zip(best[1], res.stakes, res.payouts)]
        points = {lg["point"] for lg in legs}
        is_middle = market != "h2h" and len({abs(p) for p in points if p is not None}) > 1
        summary = " + ".join(
            f"{lg['outcome']} {'' if lg['point'] is None else _fmt_point(market, lg['point'])} "
            f"{_fmt_price(lg['price'])} @ {lg['book_title']} (${lg['stake']:.2f})".replace("  ", " ")
            for lg in legs)
        top = g.iloc[0]
        rows.append({
            "game_id": gid, "sport": top["sport"], "home_team": home, "away_team": away,
            "commence_time": top["commence_time"], "market": market, "legs": legs,
            "total_implied": round(res.total_implied, 5), "profit_pct": round(res.profit_pct * 100, 3),
            "guaranteed_profit": round(res.guaranteed_profit, 2), "bankroll": bankroll,
            "is_middle": is_middle, "summary": summary,
        })
    out = pd.DataFrame(rows, columns=COLUMNS)
    return out.sort_values("profit_pct", ascending=False).reset_index(drop=True) if not out.empty else out


def _fmt_price(p: int) -> str:
    return f"+{p}" if p > 0 else str(p)


def _fmt_point(market: str, p: float) -> str:
    if market == "totals":
        return f"{p:g}"
    return f"+{p:g}" if p > 0 else ("PK" if p == 0 else f"{p:g}")

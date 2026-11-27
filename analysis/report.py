"""Run every analysis over a latest-odds frame (and history), shared by the pipeline and dashboard."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

import pandas as pd

from analysis.arbitrage import find_arbitrage
from analysis.best_lines import best_lines
from analysis.ev import find_ev
from analysis.fair import fair_probabilities, prepare
from analysis.movement import line_movement
from analysis.odds_math import format_american, format_point
from analysis.outliers import find_outliers
from analysis.timing import entry_signals


@dataclass
class AnalysisResult:
    latest: pd.DataFrame
    fair: pd.DataFrame
    best: pd.DataFrame
    ev: pd.DataFrame
    arbs: pd.DataFrame
    outliers: pd.DataFrame
    movement: pd.DataFrame = field(default_factory=pd.DataFrame)
    signals: pd.DataFrame = field(default_factory=pd.DataFrame)

    def summary(self) -> dict:
        m = self.movement
        big = m[m["is_big_move"] & (m["book"] == "consensus")] if not m.empty else m
        return {
            "games": int(self.latest["game_id"].nunique()) if not self.latest.empty else 0,
            "books": int(self.latest["book"].nunique()) if not self.latest.empty else 0,
            "ev_bets": len(self.ev),
            "arbs": len(self.arbs),
            "outliers": len(self.outliers),
            "big_moves": int(len(big)),
            "top_edge_pct": float(self.ev["edge_pct"].max()) if not self.ev.empty else None,
            "top_arb_pct": float(self.arbs["profit_pct"].max()) if not self.arbs.empty else None,
            "buy_now": int((self.signals["signal"] == "BUY NOW").sum()) if not self.signals.empty else 0,
        }


def run_analysis(latest: pd.DataFrame, cfg: dict, now: datetime, history: pd.DataFrame | None = None,
                 books: list[str] | None = None, min_edge_pct: float | None = None,
                 bankroll: float | None = None) -> AnalysisResult:
    """`books` limits which books you can bet (best line / EV / arbs); fair odds always use every book."""
    a = cfg["analysis"]
    min_edge = a["min_edge_pct"] if min_edge_pct is None else min_edge_pct
    bank = a["bankroll"] if bankroll is None else bankroll
    latest = prepare(latest)
    fair = fair_probabilities(latest, sharp_book=a.get("sharp_book"), min_books=int(a["consensus_min_books"]),
                              method=a.get("devig_method", "multiplicative"))
    bettable = latest if books is None else latest[latest["book"].isin(books)]
    movement = pd.DataFrame()
    if history is not None and not history.empty:
        keep = None if books is None else set(books) | {a.get("sharp_book")}  # sharp moves feed timing signals
        hist = history if keep is None else history[history["book"].isin(keep)]
        movement = line_movement(hist, now, a["movement"])
    signals = entry_signals(latest, fair, movement, cfg, now, books=books)
    return AnalysisResult(
        latest=latest,
        fair=fair,
        best=best_lines(bettable),
        ev=find_ev(bettable, fair, min_edge_pct=min_edge, max_edge_pct=a.get("max_edge_pct", 25.0),
                   max_price=a.get("max_underdog_price")),
        arbs=find_arbitrage(bettable, bankroll=bank,
                            all_combinations=bool(a.get("arbitrage", {}).get("all_combinations", True))),
        outliers=find_outliers(bettable, a["outliers"], min_books=int(a["consensus_min_books"])),
        movement=movement,
        signals=signals,
    )


def describe_bet(market: str, outcome: str, point) -> str:
    if market == "h2h":
        return f"{outcome} ML"
    if market == "totals":
        return f"{outcome} {format_point(point, signed=False)}"
    return f"{outcome} {format_point(point)}"


def opportunities(res: AnalysisResult, alert_min_edge: float) -> list[dict]:
    """Stable-keyed opportunities for de-duplicated alerts.

    EV key ignores the exact price so small price wiggles don't re-alert; a different
    book or number is a new opportunity. Arb key is the set of books + numbers.
    """
    out = []
    for r in res.ev.itertuples(index=False):
        if r.edge_pct < alert_min_edge or r.suspicious:
            continue
        key = f"ev|{r.game_id}|{r.market}|{r.outcome}|{'' if pd.isna(r.point) else r.point}|{r.book}"
        out.append({"key": key, "kind": "ev", "game_id": r.game_id, "sport": r.sport, "value": float(r.edge_pct),
                    "details": {"matchup": f"{r.away_team} @ {r.home_team}", "kickoff": r.commence_time,
                                "bet": describe_bet(r.market, r.outcome, r.point),
                                "book": r.book_title, "price": format_american(r.price),
                                "fair": format_american(r.fair_american), "fair_source": r.fair_source,
                                "edge_pct": r.edge_pct, "ev_per_100": r.ev_per_100}})
    for r in res.arbs.itertuples(index=False):
        legs_key = ";".join(sorted(f"{lg['book']}:{lg['outcome']}:{lg['point']}" for lg in r.legs))
        out.append({"key": f"arb|{r.game_id}|{r.market}|{legs_key}", "kind": "arb", "game_id": r.game_id,
                    "sport": r.sport, "value": float(r.profit_pct),
                    "details": {"matchup": f"{r.away_team} @ {r.home_team}", "kickoff": r.commence_time,
                                "market": r.market, "profit_pct": r.profit_pct, "summary": r.summary,
                                "bankroll": r.bankroll, "is_middle": bool(r.is_middle)}})
    return out

"""One fetch-and-analyze cycle: pull odds -> store snapshot -> check quota -> analyze -> alert."""
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import pandas as pd

from alerts.notifier import build_notifiers, send_alerts
from analysis.report import AnalysisResult, opportunities, run_analysis
from core.config import enabled_sports, sport_label
from db import repository as repo
from db.database import reset_database
from providers.base import OddsProvider, ProviderError
from scheduler.quota import QuotaStatus, assess_quota

log = logging.getLogger("pipeline")
_RUN_LOCK = threading.Lock()  # main and near-kickoff jobs never overlap


@dataclass
class CycleResult:
    status: str = "ok"
    rows: int = 0
    games: int = 0
    credits: int = 0
    quota: QuotaStatus | None = None
    analyses: dict[str, AnalysisResult] = field(default_factory=dict)
    new_opportunities: list[dict] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def bettable_books(cfg: dict, latest: pd.DataFrame) -> list[str] | None:
    excluded = set(cfg["analysis"].get("non_bettable_books") or [])
    if not excluded or latest.empty:
        return None
    return [b for b in latest["book"].unique() if b not in excluded]


def analyze_sport(cfg: dict, engine, sport: str, now: datetime) -> AnalysisResult:
    latest = repo.latest_odds(engine, sport=sport, now=now)
    history = repo.odds_history(engine, game_ids=latest["game_id"].unique().tolist()) if not latest.empty else None
    return run_analysis(latest, cfg, now, history=history, books=bettable_books(cfg, latest))


def check_quota(cfg: dict, engine, run_cost: int, now: datetime) -> QuotaStatus | None:
    q = repo.latest_quota(engine)
    if not q:
        return None
    observed = repo.credits_used_since(engine, now - timedelta(hours=24))
    status = assess_quota(q["remaining"], q["used"], run_cost, observed,
                          cfg["schedule"]["interval_minutes"], now,
                          reset_day=int(cfg["quota"]["reset_day_of_month"]),
                          warn_threshold_pct=float(cfg["quota"]["warn_threshold_pct"]))
    log.info("API quota: remaining=%s used=%s this_run=%s", q["remaining"], q["used"], run_cost)
    if not status.ok:
        log.warning(status.message)
    elif status.low:
        log.warning("Quota low: %s", status.message)
    else:
        log.info(status.message)
    return status


def log_analysis(sport_name: str, res: AnalysisResult) -> None:
    s = res.summary()
    log.info("[%s] %d games, %d books | +EV: %d | arbs: %d | big moves: %d | outliers: %d",
             sport_name, s["games"], s["books"], s["ev_bets"], s["arbs"], s["big_moves"], s["outliers"])
    for r in res.arbs.head(5).itertuples(index=False):
        log.info("[%s] ARB %.2f%% %s @ %s %s: %s", sport_name, r.profit_pct, r.away_team, r.home_team, r.market,
                 r.summary)
    for r in res.ev.head(5).itertuples(index=False):
        pt = "" if pd.isna(r.point) else f" {r.point:+g}" if r.market == "spreads" else f" {r.point:g}"
        log.info("[%s] +EV %.2f%% %s @ %s: %s%s %+d @ %s (fair %+.0f, %s)", sport_name, r.edge_pct, r.away_team,
                 r.home_team, r.outcome, pt, r.price, r.book_title, r.fair_american, r.fair_source)


def process_opportunities(cfg: dict, engine, analyses: dict[str, AnalysisResult], now: datetime) -> list[dict]:
    alert_cfg = cfg["alerts"]
    opps: list[dict] = []
    for res in analyses.values():
        for o in opportunities(res, float(alert_cfg.get("min_edge_pct", cfg["analysis"]["min_edge_pct"]))):
            if o["kind"] == "ev" and not alert_cfg.get("include_ev", True):
                continue
            if o["kind"] == "arb" and not alert_cfg.get("include_arbitrage", True):
                continue
            opps.append(o)
    new = repo.upsert_opportunities(engine, opps, now)
    if new:
        log.info("%d new opportunit%s", len(new), "y" if len(new) == 1 else "ies")
    notifiers = build_notifiers(cfg)
    if notifiers and new and send_alerts(notifiers, new):
        repo.mark_alerted(engine, [o["key"] for o in new], now)
    return new


def run_cycle(cfg: dict, engine, provider: OddsProvider, sports: list[str] | None = None,
              trigger: str = "manual") -> CycleResult:
    sports = sports or enabled_sports(cfg)
    if not _RUN_LOCK.acquire(blocking=False):
        log.info("Another cycle is running; skipping %s run", trigger)
        return CycleResult(status="skipped")
    run_id = repo.start_run(engine, trigger, sports)
    result = CycleResult()
    try:
        now = datetime.now(timezone.utc)
        markets = cfg["provider"]["markets"]
        fetched: list[str] = []
        for sport in sports:
            name = sport_label(cfg, sport)
            days = float(cfg["sports"].get(sport, {}).get("lookahead_days", 8))
            try:
                fr = provider.fetch_odds(sport, markets, commence_from=now, commence_to=now + timedelta(days=days))
            except ProviderError as exc:
                msg = f"[{name}] fetch failed: {exc}"
                log.error(msg)
                result.errors.append(msg)
                continue
            except Exception as exc:  # never let one sport kill the scheduler
                msg = f"[{name}] unexpected fetch error: {exc!r}"
                log.exception(msg)
                result.errors.append(msg)
                continue
            n = repo.save_fetch(engine, fr, provider.name)
            result.rows += n
            result.games += len(fr.game_ids)
            result.credits += fr.quota.last_cost
            fetched.append(sport)
            log.info("[%s] stored %d rows for %d upcoming games (%d request(s), %d credits)",
                     name, n, len(fr.game_ids), fr.requests_made, fr.quota.last_cost)

        result.quota = check_quota(cfg, engine, result.credits, now)

        for sport in fetched:
            try:
                res = analyze_sport(cfg, engine, sport, now)
                result.analyses[sport] = res
                log_analysis(sport_label(cfg, sport), res)
            except Exception as exc:
                msg = f"[{sport_label(cfg, sport)}] analysis failed: {exc!r}"
                log.exception(msg)
                result.errors.append(msg)

        try:
            result.new_opportunities = process_opportunities(cfg, engine, result.analyses, now)
        except Exception as exc:
            log.exception("alerting failed: %r", exc)
            result.errors.append(f"alerts: {exc!r}")

        if result.errors:
            result.status = "error" if not fetched else "partial"
        return result
    finally:
        summary = {s: r.summary() for s, r in result.analyses.items()}
        if result.errors:
            summary["errors"] = result.errors
        repo.finish_run(engine, run_id, result.status, result.games, result.rows, result.credits, summary)
        _RUN_LOCK.release()


def seed_demo(cfg: dict, engine_url: str, provider) -> None:
    """Reset the demo DB and load every saved sample snapshot so line history exists."""
    engine = reset_database(engine_url)
    for sport in enabled_sports(cfg):
        snaps = provider.history(sport, cfg["provider"]["markets"])
        for fr in snaps[:-1]:  # the newest snapshot is ingested by the normal cycle
            repo.save_fetch(engine, fr, "demo")
        log.info("[%s] demo: seeded %d historical snapshots", sport_label(cfg, sport), max(0, len(snaps) - 1))

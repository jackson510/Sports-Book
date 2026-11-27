"""APScheduler wiring: hourly main job + optional quota-aware near-kickoff polling."""
from __future__ import annotations

import logging
import signal
from datetime import datetime, timedelta, timezone

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from core.config import enabled_sports, sport_label
from db import repository as repo
from scheduler.pipeline import check_quota, run_cycle
from scheduler.quota import can_afford_extra_poll

log = logging.getLogger("scheduler")


def main_trigger(interval_minutes: int):
    """Align to the clock when possible: 60 -> every hour on the hour, 30 -> :00/:30, 120 -> every 2h."""
    n = int(interval_minutes)
    if n < 60 and 60 % n == 0:
        return CronTrigger(minute=f"*/{n}", timezone=timezone.utc)
    if n % 60 == 0 and 24 % (n // 60) == 0:
        return CronTrigger(hour=f"*/{n // 60}", minute=0, timezone=timezone.utc)
    return IntervalTrigger(minutes=n, timezone=timezone.utc)


def sports_near_kickoff(cfg: dict, engine, now: datetime) -> list[str]:
    nk = cfg["schedule"]["near_kickoff"]
    window = timedelta(hours=float(nk["hours_before_kickoff"]))
    min_gap = timedelta(minutes=max(1.0, float(nk["interval_minutes"]) - 2))
    kickoffs = repo.next_kickoffs(engine, now)
    due = []
    for sport in enabled_sports(cfg):
        k = kickoffs.get(sport)
        if not k or k - now > window:
            continue
        last = repo.last_pull_time(engine, sport)
        if last and now - last < min_gap:
            continue  # main job (or a previous extra poll) just ran
        due.append(sport)
    return due


def near_kickoff_tick(cfg: dict, engine, provider) -> None:
    now = datetime.now(timezone.utc)
    due = sports_near_kickoff(cfg, engine, now)
    if not due:
        return
    # estimate cost of an extra poll from the last few runs (credits per sport)
    runs = repo.recent_runs(engine, limit=5)
    per_sport = 0.0
    if not runs.empty:
        ok = runs[runs["credits"] > 0]
        if not ok.empty:
            per_sport = (ok["credits"] / ok["sports"].str.count(",").add(1)).mean()
    extra_cost = int(round(per_sport * len(due)))
    status = check_quota(cfg, engine, int(round(per_sport * len(enabled_sports(cfg)))), now)
    if provider.name != "demo":
        if status is None or not can_afford_extra_poll(status, extra_cost,
                                                       int(cfg["schedule"]["near_kickoff"]["min_quota_reserve"])):
            log.info("Near-kickoff poll for %s skipped to protect the quota", ", ".join(due))
            return
    log.info("Near-kickoff poll: %s", ", ".join(sport_label(cfg, s) for s in due))
    run_cycle(cfg, engine, provider, sports=due, trigger="near_kickoff")


def build_scheduler(cfg: dict, engine, provider) -> BlockingScheduler:
    sched = BlockingScheduler(timezone=timezone.utc,
                              job_defaults={"coalesce": True, "max_instances": 1, "misfire_grace_time": 600})
    interval = int(cfg["schedule"]["interval_minutes"])
    sched.add_job(run_cycle, main_trigger(interval), args=[cfg, engine, provider], kwargs={"trigger": "scheduled"},
                  id="fetch_and_analyze", name=f"fetch+analyze every {interval} min")
    nk = cfg["schedule"]["near_kickoff"]
    if nk.get("enabled"):
        sched.add_job(near_kickoff_tick, IntervalTrigger(minutes=int(nk["interval_minutes"]), timezone=timezone.utc),
                      args=[cfg, engine, provider], id="near_kickoff",
                      name=f"near-kickoff poll every {nk['interval_minutes']} min")
    return sched


def run_scheduler(cfg: dict, engine, provider) -> None:
    sched = build_scheduler(cfg, engine, provider)

    def _stop(signum, _frame):
        log.info("Received signal %s, shutting down scheduler", signum)
        sched.shutdown(wait=False)

    signal.signal(signal.SIGTERM, _stop)
    if cfg["schedule"].get("run_on_start", True):
        log.info("Running initial fetch on start")
        run_cycle(cfg, engine, provider, trigger="startup")
    now = datetime.now(timezone.utc)
    for job in sched.get_jobs():
        nxt = job.trigger.get_next_fire_time(None, now)
        log.info("Scheduled job: %s (next run %s)", job.name, f"{nxt:%Y-%m-%d %H:%M %Z}" if nxt else "n/a")
    log.info("Scheduler started (Ctrl+C to stop)")
    try:
        sched.start()
    except (KeyboardInterrupt, SystemExit):
        log.info("Scheduler stopped")

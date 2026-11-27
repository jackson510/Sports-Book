"""API quota projection: will the remaining credits last until the plan resets?"""
from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone


def next_reset(now: datetime, reset_day: int) -> datetime:
    """Next monthly reset at 00:00 UTC on `reset_day` (clamped to the month's length)."""
    def on(year: int, month: int) -> datetime:
        day = min(reset_day, calendar.monthrange(year, month)[1])
        return datetime(year, month, day, tzinfo=timezone.utc)

    candidate = on(now.year, now.month)
    if candidate <= now:
        year, month = (now.year + 1, 1) if now.month == 12 else (now.year, now.month + 1)
        candidate = on(year, month)
    return candidate


def runs_per_day(interval_minutes: float) -> float:
    return 1440.0 / max(1.0, float(interval_minutes))


@dataclass
class QuotaStatus:
    remaining: int | None
    used: int | None
    run_cost: int
    days_left: float
    runs_left: float
    projected_need: float
    ok: bool
    low: bool
    message: str


def assess_quota(remaining: int | None, used: int | None, run_cost: int, observed_24h: int | None,
                 interval_minutes: float, now: datetime, reset_day: int = 1,
                 warn_threshold_pct: float = 10.0) -> QuotaStatus:
    """Project credits needed until reset from the scheduled rate (and the observed 24h rate, if higher)."""
    reset = next_reset(now, reset_day)
    days_left = max(0.0, (reset - now).total_seconds() / 86400.0)
    runs_left = days_left * runs_per_day(interval_minutes)
    daily_scheduled = run_cost * runs_per_day(interval_minutes)
    daily = max(daily_scheduled, float(observed_24h or 0))
    need = daily * days_left

    if remaining is None:
        return QuotaStatus(remaining, used, run_cost, days_left, runs_left, need, True, False,
                           "quota headers not available")
    ok = remaining >= need
    total = (remaining or 0) + (used or 0)
    low = total > 0 and remaining / total * 100 < warn_threshold_pct
    if ok:
        msg = (f"{remaining} credits remaining, ~{need:.0f} needed until reset on {reset:%Y-%m-%d} "
               f"({days_left:.1f} days at ~{daily:.0f}/day)")
    else:
        if daily > 0:
            lasts_days = remaining / daily
            runs_out = now + timedelta(days=lasts_days)
            max_rate = remaining / days_left if days_left else remaining
            suggest = (run_cost * 1440 / max_rate) if max_rate > 0 and run_cost else None
            msg = (f"QUOTA WILL RUN OUT: {remaining} credits remaining but ~{need:.0f} needed until reset on "
                   f"{reset:%Y-%m-%d}. At ~{daily:.0f}/day credits run out around {runs_out:%Y-%m-%d %H:%M} UTC."
                   + (f" Increase schedule.interval_minutes to >= {suggest:.0f} or reduce sports/markets/regions."
                      if suggest else ""))
        else:
            msg = f"{remaining} credits remaining"
    return QuotaStatus(remaining, used, run_cost, days_left, runs_left, need, ok, low, msg)


def can_afford_extra_poll(status: QuotaStatus, extra_cost: int, reserve: int) -> bool:
    """Allow an extra near-kickoff poll only if the base schedule is still covered afterwards."""
    if status.remaining is None:
        return False
    return status.remaining - extra_cost - reserve >= status.projected_need


def interval_costs(run_cost: int, remaining: int | None, now: datetime, reset_day: int,
                   options: list[int]) -> list[dict]:
    """Projected credit use until the next reset for each update-interval choice."""
    reset = next_reset(now, reset_day)
    days_left = max(0.0, (reset - now).total_seconds() / 86400.0)
    rows = []
    for minutes in options:
        per_day = run_cost * runs_per_day(minutes)
        need = per_day * days_left
        rows.append({
            "minutes": int(minutes),
            "runs_per_day": round(runs_per_day(minutes), 1),
            "credits_per_day": round(per_day),
            "credits_per_30_days": round(per_day * 30),
            "credits_until_reset": round(need),
            "fits_quota": None if remaining is None else bool(remaining >= need),
        })
    return rows

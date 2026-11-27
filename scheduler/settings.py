"""Update interval chosen in the dashboard (stored in the DB), falling back to config.yaml."""
from __future__ import annotations

from db import repository as repo

INTERVAL_KEY = "interval_minutes"


def interval_options(cfg: dict) -> list[int]:
    return sorted({int(x) for x in cfg["schedule"].get("interval_options") or [5, 10, 15, 30, 45, 60, 120, 300]})


def interval_label(minutes: int) -> str:
    """5 -> '5 minutes', 120 -> '2 hours', 300 -> '5 hours'."""
    minutes = int(minutes)
    if minutes >= 60 and minutes % 60 == 0:
        hours = minutes // 60
        return f"{hours} hour" + ("s" if hours != 1 else "")
    return f"{minutes} minutes"


def effective_interval(cfg: dict, engine) -> int:
    """The interval the scheduler should use: dashboard choice if valid, else config.yaml."""
    saved = repo.get_setting(engine, INTERVAL_KEY)
    if saved is not None:
        try:
            val = int(saved)
        except ValueError:
            val = None
        if val in interval_options(cfg):
            return val
    return int(cfg["schedule"]["interval_minutes"])


def save_interval(cfg: dict, engine, minutes: int) -> int:
    minutes = int(minutes)
    if minutes not in interval_options(cfg):
        raise ValueError(f"interval must be one of {interval_options(cfg)}, got {minutes}")
    repo.set_setting(engine, INTERVAL_KEY, str(minutes))
    return minutes

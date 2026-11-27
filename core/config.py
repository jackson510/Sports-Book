"""Load config.yaml (with defaults) and .env secrets."""
from __future__ import annotations

import copy
import os
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config.yaml"

DEFAULTS: dict[str, Any] = {
    "sports": {
        "americanfootball_nfl": {"label": "NFL", "enabled": True, "lookahead_days": 8},
        "americanfootball_ncaaf": {"label": "NCAAF", "enabled": True, "lookahead_days": 8},
    },
    "provider": {
        "name": "the_odds_api",
        "base_url": "https://api.the-odds-api.com/v4",
        "markets": ["h2h", "spreads", "totals"],
        "regions": ["us", "us2"],
        "bookmakers": [],
        "reference_bookmakers": ["pinnacle"],
        "extra_bookmakers": ["underdog"],
        "timeout_seconds": 20,
        "max_retries": 5,
        "backoff_base_seconds": 2,
    },
    "database": {"url": "sqlite:///data/odds.db", "demo_url": "sqlite:///data/demo.db"},
    "schedule": {
        "interval_minutes": 60,
        "interval_options": [5, 10, 15, 30, 45, 60, 120, 300],
        "run_on_start": True,
        "near_kickoff": {
            "enabled": True,
            "hours_before_kickoff": 3,
            "interval_minutes": 20,
            "min_quota_reserve": 500,
        },
    },
    "quota": {"reset_day_of_month": 1, "warn_threshold_pct": 10},
    "analysis": {
        "sharp_book": "pinnacle",
        "non_bettable_books": ["pinnacle"],
        "devig_method": "multiplicative",
        "consensus_min_books": 3,
        "min_edge_pct": 2.0,
        "max_edge_pct": 25.0,
        "max_underdog_price": 1500,
        "bankroll": 1000,
        "arbitrage": {"all_combinations": True, "near_miss_pct": 1.0},
        "timing": {"momentum_pct": 0.5, "points_to_pct": 3.0, "urgent_hours": 6, "cashout_hours": 1,
                   "watch_edge_pct": -1.5},
        "outliers": {"spread_points": 1.0, "total_points": 1.0, "moneyline_prob_pct": 4.0, "stale_minutes": 90},
        "movement": {
            "windows_hours": [1, 6, 24],
            "big_spread_move": 1.5,
            "big_total_move": 2.0,
            "big_moneyline_prob_move_pct": 5.0,
            "key_numbers": {"americanfootball_nfl": [3, 7], "americanfootball_ncaaf": []},
        },
    },
    "alerts": {
        "enabled": False,
        "min_edge_pct": 3.0,
        "include_arbitrage": True,
        "include_ev": True,
        "discord": {"enabled": False},
        "email": {"enabled": False},
    },
    "logging": {"file": "logs/sportsbook.log", "level": "INFO", "max_bytes": 5 * 1024 * 1024, "backup_count": 5},
    "dashboard": {"refresh_seconds": 300, "timezone": "America/New_York"},
}


def deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for key, val in (override or {}).items():
        if isinstance(val, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], val)
        else:
            out[key] = copy.deepcopy(val)
    return out


def load_config(path: str | os.PathLike | None = None) -> dict[str, Any]:
    """Merge config.yaml over the defaults and load .env into the environment."""
    load_dotenv(PROJECT_ROOT / ".env")
    cfg_path = Path(path) if path else DEFAULT_CONFIG_PATH
    user_cfg: dict = {}
    if cfg_path.exists():
        with open(cfg_path, "r", encoding="utf-8") as fh:
            user_cfg = yaml.safe_load(fh) or {}
    cfg = deep_merge(DEFAULTS, user_cfg)
    # User-provided sport blocks replace (not merge into) the defaults so a sport can be removed.
    if "sports" in user_cfg:
        cfg["sports"] = {k: deep_merge({"label": k, "enabled": True, "lookahead_days": 8}, v or {})
                         for k, v in user_cfg["sports"].items()}
    return cfg


def resolve_path(p: str | os.PathLike) -> Path:
    """Resolve a path relative to the project root."""
    path = Path(p)
    return path if path.is_absolute() else PROJECT_ROOT / path


def resolve_db_url(url: str) -> str:
    """Make relative sqlite paths relative to the project root and ensure the directory exists."""
    prefix = "sqlite:///"
    if url.startswith(prefix) and not url.startswith(prefix + "/") and ":memory:" not in url:
        path = resolve_path(url[len(prefix):])
        path.parent.mkdir(parents=True, exist_ok=True)
        return prefix + str(path)
    return url


def enabled_sports(cfg: dict) -> list[str]:
    return [k for k, v in cfg["sports"].items() if v.get("enabled", True)]


def sport_label(cfg: dict, sport_key: str) -> str:
    return cfg["sports"].get(sport_key, {}).get("label", sport_key)


def get_api_key() -> str | None:
    key = os.environ.get("ODDS_API_KEY", "").strip()
    return key or None

"""Console + rotating file logging."""
from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler

from core.config import resolve_path

_CONFIGURED = False


def setup_logging(cfg: dict, console: bool = True) -> None:
    global _CONFIGURED
    if _CONFIGURED:
        return
    log_cfg = cfg.get("logging", {})
    level = getattr(logging, str(log_cfg.get("level", "INFO")).upper(), logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s [%(name)s] %(message)s", "%Y-%m-%d %H:%M:%S")

    root = logging.getLogger()
    root.setLevel(level)

    log_file = resolve_path(log_cfg.get("file", "logs/sportsbook.log"))
    log_file.parent.mkdir(parents=True, exist_ok=True)
    fh = RotatingFileHandler(
        log_file,
        maxBytes=int(log_cfg.get("max_bytes", 5 * 1024 * 1024)),
        backupCount=int(log_cfg.get("backup_count", 5)),
        encoding="utf-8",
    )
    fh.setFormatter(fmt)
    root.addHandler(fh)

    if console:
        ch = logging.StreamHandler()
        ch.setFormatter(fmt)
        root.addHandler(ch)

    # Quiet noisy libraries
    for noisy in ("urllib3", "apscheduler.executors.default", "sqlalchemy.engine"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    _CONFIGURED = True

"""NCAAF team -> conference lookup via longest school-name prefix."""
from __future__ import annotations

import re
import unicodedata
from functools import lru_cache
from pathlib import Path

import yaml

from core.config import PROJECT_ROOT

CONFERENCE_FILE = PROJECT_ROOT / "data" / "ncaaf_conferences.yaml"


def normalize(name: str) -> str:
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    s = s.lower().replace("&", "&")
    s = re.sub(r"[^a-z0-9& ]+", " ", s)       # "Miami (OH)" -> "miami  oh ", "Hawai'i" -> "hawai i"
    s = s.replace("hawai i", "hawaii")
    return re.sub(r"\s+", " ", s).strip()


@lru_cache(maxsize=4)
def _load(path: str) -> list[tuple[str, str]]:
    data = yaml.safe_load(Path(path).read_text()) or {}
    pairs = [(normalize(school), conf) for conf, schools in data.items() for school in schools or []]
    return sorted(pairs, key=lambda p: len(p[0]), reverse=True)  # longest prefix first


def conference_for(team: str, path: Path | str = CONFERENCE_FILE) -> str | None:
    n = normalize(team)
    for school, conf in _load(str(path)):
        if n == school or n.startswith(school + " "):
            return conf
    return None

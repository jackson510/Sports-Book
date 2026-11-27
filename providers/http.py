"""HTTP GET with retries + exponential backoff for timeouts, 429s and 5xx errors."""
from __future__ import annotations

import logging
import random
import re
import time
from typing import Callable

import requests

from providers.base import ProviderError

log = logging.getLogger(__name__)

RETRYABLE_STATUS = {429, 500, 502, 503, 504}


def mask_secrets(text: str) -> str:
    return re.sub(r"(apiKey=)[^&\s]+", r"\1***", text)


def backoff_delay(attempt: int, base: float, retry_after: str | None = None, cap: float = 120.0) -> float:
    """Delay before retry number `attempt` (1-based). Honours Retry-After when present."""
    if retry_after:
        try:
            return min(cap, max(0.0, float(retry_after)))
        except ValueError:
            pass
    delay = base * (2 ** (attempt - 1))
    return min(cap, delay + random.uniform(0, base))


def get_with_retry(
    session: requests.Session,
    url: str,
    params: dict,
    timeout: float = 20,
    max_retries: int = 5,
    backoff_base: float = 2.0,
    sleep: Callable[[float], None] = time.sleep,
) -> requests.Response:
    """GET `url`, retrying transient failures. Raises ProviderError when out of retries."""
    attempt = 0
    while True:
        attempt += 1
        try:
            resp = session.get(url, params=params, timeout=timeout)
        except (requests.Timeout, requests.ConnectionError) as exc:
            if attempt > max_retries:
                raise ProviderError(f"network error after {attempt} attempts: {mask_secrets(str(exc))}",
                                    retryable=True) from exc
            delay = backoff_delay(attempt, backoff_base)
            log.warning("Network error (%s), retry %d/%d in %.1fs", type(exc).__name__, attempt, max_retries, delay)
            sleep(delay)
            continue

        if resp.status_code < 400:
            return resp

        body = mask_secrets(resp.text[:300])
        if resp.status_code in RETRYABLE_STATUS and attempt <= max_retries:
            delay = backoff_delay(attempt, backoff_base, resp.headers.get("Retry-After"))
            log.warning("HTTP %s from provider (%s), retry %d/%d in %.1fs",
                        resp.status_code, body, attempt, max_retries, delay)
            sleep(delay)
            continue

        hint = ""
        if resp.status_code == 401:
            hint = " (check ODDS_API_KEY in .env)"
        elif resp.status_code == 429:
            hint = " (rate limited or out of quota)"
        raise ProviderError(f"HTTP {resp.status_code}{hint}: {body}",
                            status=resp.status_code, retryable=resp.status_code in RETRYABLE_STATUS)

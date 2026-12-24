"""Shared constants and helpers for HTTP requests."""

from __future__ import annotations

import time

import requests

HEADERS = {"User-Agent": "wikipedia-reliable-sources/1.0"}
_MAX_RETRIES = 6


def get_json(url: str, params: dict) -> dict:
    """GET a JSON API response, backing off on rate-limit replies (429/503)."""
    delay = 1.0
    resp = None
    for _ in range(_MAX_RETRIES):
        resp = requests.get(url, params=params, headers=HEADERS, timeout=30)
        if resp.status_code in (429, 503):
            try:
                wait = float(resp.headers.get("Retry-After", ""))
            except ValueError:
                wait = delay
            time.sleep(wait)
            delay = min(delay * 2, 30.0)
            continue
        resp.raise_for_status()
        return resp.json()
    resp.raise_for_status()  # retries exhausted; 429/503 always raises here
    return resp.json()  # unreachable, kept for return-type completeness

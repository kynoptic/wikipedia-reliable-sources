import sys
from pathlib import Path
from typing import Any

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import common
from scripts.fetch_perennial_sources import fetch_subpage


class Reply:
    def __init__(self, status_code: int, data: dict | None = None) -> None:
        self.status_code = status_code
        self._data = data or {}
        self.headers: dict = {}

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))

    def json(self) -> dict:
        return self._data


def test_fetchers_retry_when_rate_limited(monkeypatch: Any) -> None:
    page = {"query": {"pages": {"1": {"revisions": [{"*": "text"}]}}}}
    replies = iter([Reply(429), Reply(503), Reply(200, page)])
    slept: list[float] = []
    monkeypatch.setattr(requests, "get", lambda *a, **k: next(replies))
    monkeypatch.setattr(common.time, "sleep", slept.append)
    assert fetch_subpage("Any") == "text"
    assert slept == [1.0, 2.0]  # no Retry-After, so exponential backoff

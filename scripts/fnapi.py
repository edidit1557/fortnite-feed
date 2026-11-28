"""Small FN Api client with rate-limit handling.

FN Api (https://fn-api.cc) is an independent service that mirrors Fortnite's
game files and Epic's cloudstorage hotfix files. No key is required.
"""
from __future__ import annotations

import logging
import os
import time
from typing import Any

import requests

API_BASE = os.getenv("FN_API_BASE", "https://prod.fn-api.cc/v1").rstrip("/")
API_DOCS = "https://fn-api.cc/docs"
USER_AGENT = "FortniteGameplayFeed/3.0 (GitHub Actions; gameplay RSS)"

log = logging.getLogger(__name__)


class FnApiError(RuntimeError):
    pass


class FnApi:
    def __init__(self, session: requests.Session | None = None, base: str = API_BASE) -> None:
        self.base = base
        self.session = session or requests.Session()
        self.session.headers.setdefault("User-Agent", USER_AGENT)

    def get(self, endpoint: str, /, *, timeout: float = 120, **params: Any) -> requests.Response:
        url = f"{self.base}/{endpoint.lstrip('/')}"
        last: Exception | None = None
        for attempt in range(6):
            try:
                resp = self.session.get(url, params=params or None, timeout=timeout)
            except requests.RequestException as exc:
                last = exc
                time.sleep(2 ** attempt)
                continue
            if resp.status_code == 429:
                time.sleep(float(resp.headers.get("Retry-After") or 5) + 0.5)
                continue
            if resp.status_code in (502, 503, 504):
                last = FnApiError(f"{url} returned {resp.status_code}")
                time.sleep(5 * (attempt + 1))
                continue
            remaining = resp.headers.get("X-RateLimit-Remaining", "")
            if remaining.isdigit() and int(remaining) <= 2:
                time.sleep(float(resp.headers.get("X-RateLimit-Reset") or 5))
            if resp.status_code >= 400:
                raise FnApiError(f"{url} {params or ''} returned {resp.status_code}: {resp.text[:200]}")
            return resp
        raise FnApiError(f"Could not fetch {url}: {last}")

    def json(self, endpoint: str, /, **params: Any) -> Any:
        payload = self.get(endpoint, **params).json()
        if isinstance(payload, dict) and payload.get("statusCode") and payload.get("error"):
            raise FnApiError(f"{endpoint} error: {payload}")
        return payload

    def data(self, endpoint: str, /, **params: Any) -> Any:
        """Return ``payload['data']`` for enveloped endpoints, the payload otherwise."""
        payload = self.json(endpoint, **params)
        if isinstance(payload, dict) and "data" in payload and "status" in payload:
            return payload["data"]
        return payload

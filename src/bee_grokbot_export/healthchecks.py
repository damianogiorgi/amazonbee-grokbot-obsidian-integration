"""Healthchecks.io pings: /start, success, /fail. Never sends Bee content."""
import logging
import uuid
from typing import Any

import requests

log = logging.getLogger(__name__)


class Healthchecks:
    def __init__(self, ping_url: str | None, http: Any = requests, timeout: int = 10):
        self.url = ping_url.rstrip("/") if ping_url else None
        self.http, self.timeout = http, timeout
        self.rid = str(uuid.uuid4())

    def _ping(self, suffix: str, body: str = "") -> None:
        if not self.url:
            return
        try:
            self.http.post(f"{self.url}{suffix}", params={"rid": self.rid},
                           data=body[:1000].encode("utf-8"), timeout=self.timeout)
        except Exception as exc:  # noqa: BLE001 - monitoring must never break the job
            log.warning("healthchecks ping %r failed: %s", suffix or "/", type(exc).__name__)

    def start(self) -> None:
        self._ping("/start")

    def success(self, message: str = "") -> None:
        self._ping("", message)

    def fail(self, message: str = "") -> None:
        self._ping("/fail", message)

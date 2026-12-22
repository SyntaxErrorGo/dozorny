"""Политика приёма: какие алерты разбирать, а какие пропустить."""

from __future__ import annotations

import time
from collections.abc import Callable

from .models import Alert


class Cooldown:
    """Один и тот же алерт не разбирается чаще, чем раз в заданное число минут."""

    def __init__(self, minutes: float, clock: Callable[[], float] = time.monotonic):
        self._seconds = minutes * 60
        self._clock = clock
        self._seen: dict[str, float] = {}

    def decide(self, alert: Alert) -> str:
        """Возвращает accepted, resolved или cooldown."""
        if alert.status != "firing":
            return "resolved"
        now = self._clock()
        last = self._seen.get(alert.fingerprint)
        if last is not None and now - last < self._seconds:
            return "cooldown"
        self._seen[alert.fingerprint] = now
        return "accepted"

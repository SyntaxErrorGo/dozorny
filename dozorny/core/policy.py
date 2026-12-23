"""Политика приёма: какие алерты разбирать, а какие пропустить."""

from __future__ import annotations

from datetime import datetime, timedelta

from .models import Alert


def decide(alert: Alert, last_seen: datetime | None, now: datetime, cooldown: timedelta) -> str:
    """Возвращает accepted, resolved или cooldown.

    last_seen это время, когда такой же алерт принимали в прошлый раз. Оно берётся из базы,
    поэтому повторы отсекаются и после перезапуска сервиса.
    """
    if alert.status != "firing":
        return "resolved"
    if last_seen is not None and now - last_seen < cooldown:
        return "cooldown"
    return "accepted"

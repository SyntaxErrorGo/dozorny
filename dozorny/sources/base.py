from __future__ import annotations

from datetime import datetime
from string import Template
from typing import Protocol

from ..models import Alert, Evidence


class Source(Protocol):
    """Источник данных. Чтобы добавить свой, реализуй collect и впиши класс в REGISTRY."""

    name: str

    async def collect(self, alert: Alert, start: datetime, end: datetime) -> list[Evidence]: ...


def fill(text: str, alert: Alert) -> str:
    """Подставляет метки алерта: $job, $instance и так далее. Неизвестные оставляет как есть."""
    return Template(text).safe_substitute(alert.labels)

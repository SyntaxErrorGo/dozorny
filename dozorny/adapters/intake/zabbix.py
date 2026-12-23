"""Приём проблем из Zabbix.

Zabbix не шлёт вебхуки сам: в нём настраивается способ оповещения со скриптом, который отправляет
нам плоский JSON с полями события. Готовый способ оповещения лежит в deploy/zabbix.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from ...core.models import Alert

# Числовая важность не зависит от языка интерфейса и от того, как важности переименовали у заказчика.
SEVERITIES = {
    "0": "not_classified",
    "1": "information",
    "2": "warning",
    "3": "average",
    "4": "high",
    "5": "disaster",
}
# Макрос, который эта версия Zabbix не знает, приходит как есть: {EVENT.TIMESTAMP}
_UNRESOLVED = re.compile(r"^\{[A-Z0-9_.]+\}$")
# Возраст события Zabbix пишет словами: «45s», «3m 10s», «1d 2h 5m»
_AGE_PART = re.compile(r"(\d+)\s*([smhdwMy])")
_AGE_SECONDS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800, "M": 2592000, "y": 31536000}
# Теги события становятся метками алерта, но не могут подменить метки, по которым мы ищем данные.
_RESERVED = {"alertname", "host", "host_id", "trigger_id", "event_id", "severity", "source"}


def _field(payload: dict[str, Any], name: str) -> str:
    value = str(payload.get(name) or "").strip()
    return "" if _UNRESOLVED.match(value) else value


def _tags(raw: str) -> dict[str, str]:
    try:
        items = json.loads(raw) if raw else []
    except ValueError:
        return {}
    tags: dict[str, str] = {}
    for item in items if isinstance(items, list) else []:
        if isinstance(item, dict) and item.get("tag"):
            # тег без значения это просто отметка, например «prod»
            tags.setdefault(str(item["tag"]), str(item.get("value") or "true"))
    return tags


def _started(payload: dict[str, Any], now: datetime) -> datetime:
    """Когда началась проблема.

    Точное время умеет передавать только Zabbix 7.2 и новее (макрос EVENT.TIMESTAMP). Дата и время словами
    приходят в часовом поясе получателя, и угадывать его нельзя. Поэтому для старых версий берём возраст
    события: он от пояса не зависит.
    """
    try:
        return datetime.fromtimestamp(int(_field(payload, "timestamp")), UTC)
    except (ValueError, OverflowError, OSError):
        pass
    parts = _AGE_PART.findall(_field(payload, "age"))
    if parts:
        return now - timedelta(seconds=sum(int(n) * _AGE_SECONDS[unit] for n, unit in parts))
    return now


class ZabbixIntake:
    name = "zabbix"

    def __init__(self, clock: Callable[[], datetime] = lambda: datetime.now(UTC)):
        self._clock = clock  # подменяется в тестах

    def parse(self, payload: dict[str, Any]) -> list[Alert]:
        host = _field(payload, "host")
        trigger_id = _field(payload, "trigger_id")
        name = _field(payload, "trigger_name") or _field(payload, "event_name") or "unknown"

        labels = {k: v for k, v in _tags(_field(payload, "tags")).items() if k not in _RESERVED}
        labels.update(alertname=name, source="zabbix")
        for label, value in (
            ("host", host),
            ("host_id", _field(payload, "host_id")),
            ("trigger_id", trigger_id),
            ("event_id", _field(payload, "event_id")),
            ("severity", SEVERITIES.get(_field(payload, "severity"), _field(payload, "severity").lower())),
        ):
            if value:
                labels[label] = value

        annotations = {
            key: value
            for key, value in (
                ("summary", _field(payload, "event_name")),
                ("host_name", _field(payload, "host_name")),
                ("opdata", _field(payload, "opdata")),
            )
            if value
        }
        # Один триггер на одном хосте это один и тот же алерт, сколько бы раз он ни загорался:
        # по этому отпечатку отсекаются повторы.
        fingerprint = f"zabbix:{trigger_id}:{host}" if trigger_id else f"zabbix:{host}:{name}"
        return [
            Alert(
                name=name,
                # в Zabbix 1 это проблема, 0 это восстановление
                status="firing" if _field(payload, "event_value") != "0" else "resolved",
                labels=labels,
                annotations=annotations,
                starts_at=_started(payload, self._clock()),
                fingerprint=fingerprint,
            )
        ]

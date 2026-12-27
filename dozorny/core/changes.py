"""Что менялось в системе: dozorny сравнивает два снимка карты и запоминает разницу.

Самая частая причина аварии это чьё-то изменение: выкатили новую версию, перезапустили, поменяли лимит.
В логах и метриках этого обычно нет, а в разнице двух снимков карты видно сразу.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from ..ports import Store
from .models import Alert, Evidence
from .sysmap import LOGS_ONLY, SEEN_IN_LOGS, Component, SystemMap

SOURCE = "dozorny"
TITLE = "Что менялось в системе перед алертом (время в UTC)"
MAX_LINES = 6  # модель маленькая: ей нужны два-три изменения рядом с аварией, а не вся хроника


@dataclass(frozen=True)
class Change:
    at: datetime
    namespace: str
    name: str
    text: str


def _when(component: Component, fallback: datetime) -> datetime:
    """Когда сервис запустился в последний раз. Точнее, чем время осмотра, если источник его сообщил."""
    try:
        return datetime.fromisoformat(component.started_at) if component.started_at else fallback
    except ValueError:
        return fallback


def _limits(limits: dict[str, str]) -> str:
    return ", ".join(f"{k} {v}" for k, v in sorted(limits.items())) or "без лимита"


def diff(old: SystemMap, new: SystemMap) -> list[Change]:
    """Чем новый снимок карты отличается от прошлого. Сервисы, известные только по логам, не сравниваются."""
    skip = (LOGS_ONLY, SEEN_IN_LOGS)
    before = {(c.namespace, c.name): c for c in old.components if c.kind not in skip}
    after = {(c.namespace, c.name): c for c in new.components if c.kind not in skip}
    now = new.discovered_at
    found: list[Change] = []

    def note(key: tuple[str, str], text: str, at: datetime = now) -> None:
        found.append(Change(at, key[0], key[1], text))

    for key in after.keys() - before.keys():
        note(key, f"появился ({after[key].kind})", _when(after[key], now))
    for key in before.keys() - after.keys():
        note(key, "пропал: источники его больше не видят")
    for key in before.keys() & after.keys():
        was, became = before[key], after[key]
        started = _when(became, now)
        if sorted(was.images) != sorted(became.images) and (was.images or became.images):
            note(
                key, f"сменился образ: {', '.join(was.images) or 'нет'} → {', '.join(became.images) or 'нет'}", started
            )
        elif became.started_at and was.started_at and became.started_at != was.started_at:
            note(key, "перезапущен", started)
        if was.replicas != became.replicas and None not in (was.replicas, became.replicas):
            note(key, f"число экземпляров: {was.replicas} → {became.replicas}")
        if was.down != became.down:
            if became.down:
                note(key, f"перестал работать: не работает {became.down} из {became.replicas}")
            else:
                note(key, "снова работает")
        if was.stopped != became.stopped:
            note(key, "остановлен командой" if became.stopped else "снова запущен")
        if was.memory_limits != became.memory_limits:
            note(key, f"лимит памяти: {_limits(was.memory_limits)} → {_limits(became.memory_limits)}")

    rules_before = {(a.namespace, a.name) for a in old.alerts}
    rules_after = {(a.namespace, a.name) for a in new.alerts}
    for namespace, rule in sorted(rules_after - rules_before):
        found.append(Change(now, namespace, "", f"добавлено правило алерта {rule}"))
    for namespace, rule in sorted(rules_before - rules_after):
        found.append(Change(now, namespace, "", f"убрано правило алерта {rule}"))
    return sorted(found, key=lambda c: (c.at, c.namespace, c.name))


def record(store: Store, old: dict[str, Any] | None, new: SystemMap) -> int:
    """Сравнивает новый снимок с прошлым и сохраняет разницу. Возвращает, сколько изменений найдено."""
    if old is None:
        return 0  # первый осмотр: сравнивать не с чем, а объявлять всю систему «появившейся» незачем
    found = diff(SystemMap.from_json(old), new)
    for change in found:
        store.note_change(change.at, change.namespace, change.name, change.text)
    return len(found)


def evidence_for(system_map: SystemMap | None, rows: list[dict[str, Any]], alert: Alert) -> Evidence | None:
    """Изменения сервиса, о котором алерт, и тех, от кого он зависит. Остальное модели знать незачем."""
    if system_map is None or not rows:
        return None
    home = system_map.home(alert.labels, alert.subject_values())
    job = alert.labels.get("job")
    mine = [
        c
        for c in system_map.components
        if c.namespace == home and (c.name in alert.subject_values() or (job and job in c.metrics_jobs))
    ]
    if not mine:
        return None
    names = {c.name for c in mine} | {dep for c in mine for dep in c.depends_on}
    lines = [
        f"{datetime.fromisoformat(row['at']):%H:%M:%S} {row['name']}: {row['text']}"
        for row in rows
        if row["namespace"] == home and row["name"] in names
    ]
    if not lines:
        return None
    lines = lines[-MAX_LINES:]  # ближайшие к алерту
    return Evidence(SOURCE, TITLE, "\n".join(lines), {"changes": len(lines)})


def lookback(start: datetime) -> datetime:
    """С какого момента искать изменения. Чуть раньше окна данных: выкатку делают до того, как всё сломается."""
    return start - timedelta(minutes=15)

"""Сжатие событий Kubernetes: сотня событий превращается в короткий список, где важное наверху."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime

from .logs import template

# События обычного запуска пода. Сами по себе ничего не объясняют и только занимают место.
ROUTINE = {"Pulled", "Pulling", "Created", "Started", "Scheduled"}


# Имя пода это имя сервиса плюс случайные хвосты. Kubernetes набирает их из букв без гласных и части цифр,
# поэтому хвост можно отличить от обычного слова в имени вроде node-exporter.
_TAIL = "[bcdfghjklmnpqrstvwxz2456789]"
_POD_SUFFIX = re.compile(rf"(-{_TAIL}{{5,10}})?-{_TAIL}{{5}}$")


def owner(kind: str, name: str) -> str:
    """Имя сервиса, которому принадлежит под: orders-6744cbd4d9-bndrp превращается в orders."""
    return _POD_SUFFIX.sub("", name) if kind == "Pod" else name


@dataclass(frozen=True)
class Event:
    at: datetime
    type: str  # Normal или Warning
    reason: str
    kind: str
    name: str
    message: str
    count: int = 1


def render(events: list[Event], limit: int = 20) -> str:
    """Склеивает одинаковые события, ставит предупреждения первыми, прячет рутину запуска."""
    if not events:
        return "событий за окно нет"
    groups: dict[tuple[str, str, str, str, str], list[Event]] = {}
    for ev in events:
        if ev.type != "Warning" and ev.reason in ROUTINE:
            continue
        # события разных реплик одного сервиса склеиваются в одну строку
        key = (ev.type, ev.reason, ev.kind, owner(ev.kind, ev.name), template(ev.message))
        groups.setdefault(key, []).append(ev)
    hidden = len(events) - sum(len(g) for g in groups.values())

    rows = []
    for (kind_of, reason, kind, _, _), items in groups.items():
        first, last = min(e.at for e in items), max(e.at for e in items)
        total = sum(e.count for e in items)
        sample = max(items, key=lambda e: e.at)
        when = f"{first:%H:%M:%S}" if first == last else f"{first:%H:%M:%S}..{last:%H:%M:%S}"
        times = f" (x{total})" if total > 1 else ""
        rows.append(
            (
                kind_of != "Warning",
                last,
                f"{when} {kind_of} {reason} {kind}/{sample.name}: {sample.message.strip()[:220]}{times}",
            )
        )
    rows.sort(key=lambda r: (r[0], r[1]))
    lines = [text for _, _, text in rows[:limit]]
    if len(rows) > limit:
        lines.append(f"ещё событий: {len(rows) - limit}")
    if hidden:
        lines.append(f"обычных событий запуска подов скрыто: {hidden}")
    return "\n".join(lines) if lines else "событий за окно нет"

"""Сжатие логов: тысячи строк сворачиваются в шаблоны со счётчиками.

Модель не увидит 2000 строк, а увидит 15 шаблонов: сколько раз встретился,
когда первый и последний раз, один живой пример. Это главный способ
уместить логи в контекст маленькой модели.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime

_SUBS = [
    (re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I), "<uuid>"),
    (re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b"), "<ip>"),
    (re.compile(r"\b0x[0-9a-f]+\b|\b[0-9a-f]{12,}\b", re.I), "<hex>"),
    (re.compile(r"\d+(?:[.,]\d+)?"), "<n>"),
]
_BAD = re.compile(
    r"(?i)error|exception|traceback|fatal|panic|critical|fail|refused|timeout|timed out|denied|"
    r"killed|out of memory|oom|unavailable|deadlock|too many|no space"
)
_LEVEL_BAD = {"error", "err", "critical", "crit", "fatal", "panic", "alert", "emerg"}


def template(line: str) -> str:
    for pattern, repl in _SUBS:
        line = pattern.sub(repl, line)
    return line.strip()[:300]


@dataclass
class Cluster:
    template: str
    count: int
    first: datetime
    last: datetime
    example: str
    bad: bool


def cluster(lines: list[tuple[datetime, str, str]]) -> list[Cluster]:
    """lines: (время, уровень, сообщение) в любом порядке."""
    found: dict[str, Cluster] = {}
    for ts, level, msg in lines:
        key = template(msg)
        bad = level.lower() in _LEVEL_BAD or bool(_BAD.search(msg))
        c = found.get(key)
        if c is None:
            found[key] = Cluster(key, 1, ts, ts, msg.strip()[:400], bad)
            continue
        c.count += 1
        c.bad = c.bad or bad
        if ts < c.first:
            c.first = ts
        if ts > c.last:
            c.last = ts
    return list(found.values())


def rank(clusters: list[Cluster], start: datetime, end: datetime, top: int = 15) -> list[Cluster]:
    """Сначала ошибки, потом то, что появилось недавно, потом по частоте."""
    late = start + (end - start) * 0.5

    def key(c: Cluster) -> tuple[bool, bool, int]:
        return (not c.bad, c.first < late, -c.count)

    return sorted(clusters, key=key)[:top]


def render(clusters: list[Cluster], start: datetime, end: datetime) -> str:
    late = start + (end - start) * 0.5
    out = []
    for c in clusters:
        marks = []
        if c.bad:
            marks.append("ОШИБКА")
        if c.first >= late:
            marks.append("НОВОЕ, до этого в окне не встречалось")
        head = f"x{c.count}  {c.first:%H:%M:%S}..{c.last:%H:%M:%S}"
        if marks:
            head += "  [" + "; ".join(marks) + "]"
        out.append(f"{head}\n    {c.example}")
    return "\n".join(out)


def silence(times: list[datetime], end: datetime) -> str | None:
    """Замечает, что логи оборвались до конца окна. Молчание сервиса это тоже сигнал.

    Порог зависит от ритма самого сервиса: для того, кто пишет строку в минуту, полминуты тишины это норма.
    """
    if len(times) < 20:
        return None
    first, last = min(times), max(times)
    gap = (end - last).total_seconds()
    usual = (last - first).total_seconds() / (len(times) - 1)
    if gap > max(30.0, 20 * usual):
        return f"Последняя строка лога в {last:%H:%M:%S}, после этого логов нет {gap:.0f} с до конца окна."
    return None

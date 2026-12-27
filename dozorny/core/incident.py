"""Инцидент: несколько алертов об одной поломке и память о том, что по такому алерту было раньше.

Здесь только чистые функции. Что считать одним инцидентом и что считать похожим случаем, решает код,
а не модель: правила простые, одинаковые от запуска к запуску и видны человеку в отчёте.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime

from .models import Alert, Evidence

SOURCE = "dozorny"
RELATED_TITLE = "Другие алерты того же инцидента (время в UTC)"
# Метки, которые отличают один алерт от другого, а не описывают, о ком он. В общий набор меток не идут.
OWN_LABELS = frozenset({"alertname", "severity", "source", "trigger_id", "event_id"})
VERDICTS = {"correct": "верно", "partial": "частично", "wrong": "неверно"}


def group_key(alert: Alert, by: Sequence[str]) -> str | None:
    """По чему алерт склеивается с соседями: первая из перечисленных меток, которая у него есть.

    Алерты с одним ключом, пришедшие почти одновременно, считаются одной поломкой.
    None значит, что склеивать этот алерт не с чем.
    """
    for label in by:
        value = alert.labels.get(label)
        if value:
            return f"{label}={value}"
    return None


def merge_labels(alert: Alert, related: Sequence[Alert]) -> Alert:
    """Алерт с метками всех алертов инцидента: по ним собираются данные.

    Один алерт пришёл из Zabbix и знает хост, другой из Alertmanager и знает job. Вместе они дают
    запросы к обоим источникам. При споре побеждает главный алерт, его собственные метки не трогаются.
    """
    labels = dict(alert.labels)
    for other in related:
        for key, value in other.labels.items():
            if key not in OWN_LABELS:
                labels.setdefault(key, value)
    return replace(alert, labels=labels)


def _about(alert: Alert) -> str:
    """О ком алерт: его метки без служебных."""
    return ", ".join(f"{k}={v}" for k, v in alert.labels.items() if k not in OWN_LABELS and not k.endswith("_id"))


def related_evidence(alert: Alert, related: Sequence[Alert]) -> Evidence | None:
    """Список соседних алертов как часть данных: модель может на него ссылаться, а код проверит цитату."""
    if not related:
        return None
    lines = []
    for other in sorted(related, key=lambda a: a.starts_at):
        delta = (other.starts_at - alert.starts_at).total_seconds()
        if abs(delta) < 1:
            when = "одновременно с разбираемым"
        else:
            when = f"на {abs(delta):.0f} с {'раньше' if delta < 0 else 'позже'} разбираемого"
        about = _about(other)
        severity = other.labels.get("severity")
        head = f"{other.starts_at:%H:%M:%S} {other.name}" + (f" [{severity}]" if severity else "")
        lines.append(f"{head} ({about}), {when}" if about else f"{head}, {when}")
        summary = other.annotations.get("summary", "")
        if summary and summary != other.name:
            lines.append(f"    {summary}")
    return Evidence(SOURCE, RELATED_TITLE, "\n".join(lines), {"alerts": len(related)})


def late_note(alert: Alert, leader_id: int, leader: Alert, key: str, finished: bool) -> str:
    """Короткое сообщение вместо второго отчёта: алерт пришёл, когда разбор той же поломки уже шёл."""
    about = _about(alert)
    delta = (alert.starts_at - leader.starts_at).total_seconds()
    when = f"через {delta:.0f} с после" if delta >= 0 else f"за {-delta:.0f} с до"
    state = "Отчёт по нему уже отправлен." if finished else "Оно ещё идёт, отчёт придёт отдельно."
    return "\n".join(
        [
            f"К расследованию №{leader_id} добавился алерт {alert.name}" + (f" ({about})" if about else ""),
            f"Загорелся в {alert.starts_at:%H:%M:%S} UTC, {when} «{leader.name}».",
            f"Похоже на ту же поломку: совпало {key}. Отдельного разбора не будет. {state}",
            "В сам разбор этот алерт не вошёл: данные собирались до него. Если это другая проблема, проверь её сам.",
        ]
    )


@dataclass(frozen=True)
class PastCase:
    """Прошлое расследование по такому же алерту."""

    id: int
    at: datetime
    result: str
    cause: str | None
    verdict: str | None


def times_word(total: int) -> str:
    """1 раз, 2 раза, 5 раз, 12 раз, 22 раза."""
    return "раза" if total % 10 in (2, 3, 4) and total % 100 not in (12, 13, 14) else "раз"


def history_lines(total: int, cases: Sequence[PastCase], days: int) -> list[str]:
    """Раздел отчёта о прошлых случаях. Пусто, если раньше такого алерта не было."""
    if not total:
        return []
    lines = [f"Раньше по этому алерту (за {days} дн. он срабатывал {total} {times_word(total)}):"]
    for case in cases:
        said = case.cause or "вывода не было"
        verdict = VERDICTS.get(case.verdict or "")
        mark = f" Оценка дежурного: {verdict}." if verdict else " Дежурный не оценил."
        lines.append(f" №{case.id}, {case.at:%d.%m %H:%M}: {said.rstrip('.')}.{mark}")
    if total > len(cases):
        lines.append(f" и ещё {total - len(cases)} раньше")
    lines.append("")
    return lines

"""Текст отчёта для человека."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from .models import Alert, Check, Diagnosis, Evidence, Playbook

CONFIDENCE = {"low": "низкая", "medium": "средняя", "high": "высокая"}


def chosen_checks(d: Diagnosis | None, playbook: Playbook | None) -> list[Check]:
    """Проверки для отчёта: те, что выбрала модель. Если она не выбрала ни одной, весь список плейбука."""
    if d is None or playbook is None or not playbook.checks:
        return []
    return [playbook.checks[n - 1] for n in d.checks] or list(playbook.checks)


def _diagnosis(d: Diagnosis, playbook: Playbook | None) -> list[str]:
    lines = [f"Вероятная причина: {d.cause}", ""]
    if d.evidence:
        lines.append("Доказательства:")
        for c in d.evidence:
            mark = "✓" if c.verified else "✗"
            lines.append(f" {mark} {c.claim}")
            if c.quote:
                lines.append(f"   «{c.quote}»" + (f" ({c.note})" if c.note else ""))
        lines.append("")
    chosen = chosen_checks(d, playbook)
    if chosen:
        lines.append(f"Что проверить (плейбук {playbook.name if playbook else ''}):")
        for i, check in enumerate(chosen, 1):
            lines += [f" {i}. {check.title}", f"    {check.command}"]
        lines.append("")
    reason = f". {d.confidence_reason}" if d.confidence_reason else ""
    lines += [f"Уверенность: {CONFIDENCE.get(d.confidence, d.confidence)}{reason}", ""]
    return lines


def render(
    alert: Alert,
    *,
    start: datetime,
    end: datetime,
    diagnosis: Diagnosis | None,
    playbook: Playbook | None,
    fallback: str,
    raw_data: str,
    evidence: list[Evidence],
    masked: int,
    note: str,
    history: Sequence[str] = (),
) -> str:
    labels = ", ".join(f"{k}={v}" for k, v in alert.labels.items() if k != "alertname")
    lines = [
        f"Разбор алерта {alert.name} ({labels})",
        f"Сработал {alert.starts_at:%H:%M:%S} UTC, окно {start:%H:%M}..{end:%H:%M}",
        "",
    ]
    if diagnosis is not None:
        lines += _diagnosis(diagnosis, playbook)
    else:
        # вывода нет: отдаём человеку причину и всё собранное как есть
        lines += [fallback, "", raw_data, ""]
    # что было по такому же алерту раньше: это пишет код из истории, модель этого раздела не видит
    lines += history
    stats = ", ".join(
        f"{ev.source}: " + ", ".join(f"{k}={v}" for k, v in ev.stats.items()) for ev in evidence if ev.stats
    )
    footer = [p for p in (stats, f"замаскировано значений: {masked}", note) if p]
    lines.append("Собрано: " + "; ".join(footer))
    return "\n".join(lines)

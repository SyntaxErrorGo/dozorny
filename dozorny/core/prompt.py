"""Сборка запроса к модели. Тексты лежат в dozorny/prompts и имеют версию."""

from __future__ import annotations

from importlib import resources

from .models import Alert, Evidence

PROMPT_VERSION = "diagnose.v1"


def system_prompt(version: str = PROMPT_VERSION) -> str:
    return resources.files("dozorny.prompts").joinpath(f"{version}.md").read_text(encoding="utf-8").strip()


def build_prompt(alert: Alert, evidence: list[Evidence]) -> str:
    labels = ", ".join(f"{k}={v}" for k, v in alert.labels.items())
    notes = "; ".join(f"{k}: {v}" for k, v in alert.annotations.items()) or "нет"
    parts = [
        f"АЛЕРТ: {alert.name}\nМетки: {labels}\nОписание: {notes}\nСработал: {alert.starts_at:%Y-%m-%d %H:%M:%S} UTC"
    ]
    parts += [f"=== {ev.title} ===\n{ev.text}" for ev in evidence]
    return "\n\n".join(parts)

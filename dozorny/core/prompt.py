"""Сборка запроса к модели. Тексты лежат в dozorny/prompts и имеют версию."""

from __future__ import annotations

from importlib import resources

from .models import Alert, Evidence, Playbook

PROMPT_VERSION = "diagnose.v3"
DATA_HEADER = "##### ДАННЫЕ (цитаты бери только отсюда) #####"


def system_prompt(version: str = PROMPT_VERSION) -> str:
    return resources.files("dozorny.prompts").joinpath(f"{version}.md").read_text(encoding="utf-8").strip()


def data_block(alert: Alert, evidence: list[Evidence]) -> str:
    """Алерт и собранные данные. По этому тексту потом проверяются цитаты."""
    labels = ", ".join(f"{k}={v}" for k, v in alert.labels.items())
    notes = "; ".join(f"{k}: {v}" for k, v in alert.annotations.items()) or "нет"
    parts = [
        f"АЛЕРТ: {alert.name}\nМетки: {labels}\nОписание: {notes}\nСработал: {alert.starts_at:%Y-%m-%d %H:%M:%S} UTC",
    ]
    parts += [f"=== {ev.title} ===\n{ev.text}" for ev in evidence]
    return "\n\n".join(parts)


def guidance_block(playbook: Playbook | None, system_context: str = "") -> str:
    """Окружение и список проверок. Это справка, а не данные."""
    parts = ["##### СПРАВКА (это не данные, цитировать отсюда нельзя) #####"]
    if system_context:
        parts.append(system_context.strip())
    if playbook and playbook.context:
        parts.append(f"Окружение: {playbook.context.strip()}")
    if playbook and playbook.checks:
        lines = [f"{i}. {c.title}" for i, c in enumerate(playbook.checks, 1)]
        parts.append(
            "Проверки, которые дежурный может запустить после твоего ответа. "
            "Их ещё никто не запускал, результатов у тебя нет. Выбери подходящие по номерам:\n" + "\n".join(lines)
        )
    else:
        parts.append("Списка проверок нет, поле checks оставь пустым.")
    # заголовок данных живёт здесь, а не в data_block: он нужен модели, а человеку в отчёте мешает
    parts.append(DATA_HEADER)
    return "\n\n".join(parts)

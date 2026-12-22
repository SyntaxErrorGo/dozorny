"""Расследование одного алерта: собрать, замаскировать, спросить модель, отправить."""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone

from prometheus_client import Counter, Histogram

from . import notify
from .llm import LLM
from .models import Alert, Evidence
from .redact import redact
from .sources.base import Source

log = logging.getLogger("dozorny")

INVESTIGATIONS = Counter("dozorny_investigations_total", "Расследования по итогу", ["result"])
SOURCE_ERRORS = Counter("dozorny_source_errors_total", "Ошибки источников", ["source"])
LLM_SECONDS = Histogram("dozorny_llm_seconds", "Время ответа модели", buckets=(1, 5, 15, 30, 60, 120, 300, 600))
LLM_TOKENS = Counter("dozorny_llm_tokens_total", "Токены модели", ["kind"])
REDACTED = Counter("dozorny_redacted_total", "Замаскированные значения")


async def _collect(source: Source, alert: Alert, start: datetime, end: datetime) -> list[Evidence]:
    try:
        return await source.collect(alert, start, end)
    except Exception as exc:  # источник недоступен: расследование всё равно продолжается
        SOURCE_ERRORS.labels(source.name).inc()
        log.warning("источник %s недоступен: %s", source.name, exc)
        return [Evidence(source.name, f"Источник {source.name}", f"недоступен: {type(exc).__name__}: {exc}", ok=False)]


def build_prompt(alert: Alert, evidence: list[Evidence]) -> str:
    labels = ", ".join(f"{k}={v}" for k, v in alert.labels.items())
    notes = "; ".join(f"{k}: {v}" for k, v in alert.annotations.items()) or "нет"
    parts = [f"АЛЕРТ: {alert.name}\nМетки: {labels}\nОписание: {notes}\nСработал: {alert.starts_at:%Y-%m-%d %H:%M:%S} UTC"]
    for ev in evidence:
        parts.append(f"=== {ev.title} ===\n{ev.text}")
    return "\n\n".join(parts)


async def investigate(alert: Alert, sources: list[Source], llm: LLM, cfg: dict) -> str:
    started = time.monotonic()
    window = cfg["window"]
    start = alert.starts_at - timedelta(minutes=window["before_min"])
    end = min(datetime.now(timezone.utc), alert.starts_at + timedelta(minutes=window["after_min"]))
    if end <= start:
        end = start + timedelta(minutes=window["before_min"])

    groups = await asyncio.gather(*(_collect(s, alert, start, end) for s in sources))
    evidence = [ev for group in groups for ev in group]

    prompt, masked = redact(build_prompt(alert, evidence))
    REDACTED.inc(masked)

    body, note, result = "", "", "ok"
    if not any(ev.ok for ev in evidence):
        body, result = "Ни один источник не ответил, разбирать нечего. Сырые ошибки источников ниже.", "no_data"
    else:
        try:
            t0 = time.monotonic()
            answer = await llm.ask(prompt)
            took = time.monotonic() - t0
            LLM_SECONDS.observe(took)
            LLM_TOKENS.labels("prompt").inc(answer.prompt_tokens)
            LLM_TOKENS.labels("completion").inc(answer.completion_tokens)
            body = answer.text
            note = f"модель {llm.model}, {took:.0f} с, токены {answer.prompt_tokens}+{answer.completion_tokens}"
        except Exception as exc:  # модель недоступна: отдаём собранное как есть
            log.warning("модель недоступна: %s", exc)
            body, result = f"Модель не ответила ({type(exc).__name__}). Вывода нет, собранные данные ниже.", "llm_failed"
    INVESTIGATIONS.labels(result).inc()

    labels = ", ".join(f"{k}={v}" for k, v in alert.labels.items() if k != "alertname")
    lines = [f"Разбор алерта {alert.name} ({labels})", f"Сработал {alert.starts_at:%H:%M:%S} UTC, окно {start:%H:%M}..{end:%H:%M}", "", body, ""]
    if result != "ok":
        lines += [prompt, ""]
    stats = ", ".join(f"{ev.source}: " + ", ".join(f"{k}={v}" for k, v in ev.stats.items()) for ev in evidence if ev.stats)
    footer = [p for p in (stats, f"замаскировано значений: {masked}", note, f"всего {time.monotonic() - started:.0f} с") if p]
    lines.append("Собрано: " + "; ".join(footer))
    report = "\n".join(lines)

    await notify.send(cfg["notify"], alert.name, report)
    return report

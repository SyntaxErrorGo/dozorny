"""Расследование одного алерта: собрать, замаскировать, спросить модель, отправить."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

from prometheus_client import Counter, Histogram

from ..ports import Collector, Notifier, Reasoner
from ..redact import redact
from .models import Alert, Evidence
from .prompt import PROMPT_VERSION, build_prompt, system_prompt

log = logging.getLogger("dozorny")

INVESTIGATIONS = Counter("dozorny_investigations_total", "Расследования по итогу", ["result"])
SOURCE_ERRORS = Counter("dozorny_source_errors_total", "Ошибки источников", ["source"])
NOTIFY_ERRORS = Counter("dozorny_notify_errors_total", "Ошибки доставки отчёта", ["notifier"])
LLM_SECONDS = Histogram("dozorny_llm_seconds", "Время ответа модели", buckets=(1, 5, 15, 30, 60, 120, 300, 600))
LLM_TOKENS = Counter("dozorny_llm_tokens_total", "Токены модели", ["kind"])
REDACTED = Counter("dozorny_redacted_total", "Замаскированные значения")


async def _collect(collector: Collector, alert: Alert, start: datetime, end: datetime) -> list[Evidence]:
    try:
        return await collector.collect(alert, start, end)
    except Exception as exc:  # источник недоступен: расследование всё равно продолжается
        SOURCE_ERRORS.labels(collector.name).inc()
        log.warning("источник %s недоступен: %s", collector.name, exc)
        text = f"недоступен: {type(exc).__name__}: {exc}"
        return [Evidence(collector.name, f"Источник {collector.name}", text, ok=False)]


async def _notify(notifier: Notifier, title: str, text: str) -> None:
    try:
        await notifier.send(title, text)
    except Exception as exc:  # один канал не должен мешать остальным
        NOTIFY_ERRORS.labels(notifier.name).inc()
        log.error("канал %s не доставил отчёт: %s", notifier.name, exc)


def window_for(
    alert: Alert, before: timedelta, after: timedelta, now: datetime | None = None
) -> tuple[datetime, datetime]:
    start = alert.starts_at - before
    end = min(now or datetime.now(UTC), alert.starts_at + after)
    if end <= start:
        end = alert.starts_at
    return start, end


async def investigate(
    alert: Alert,
    *,
    collectors: Sequence[Collector],
    reasoner: Reasoner,
    notifiers: Sequence[Notifier],
    before: timedelta,
    after: timedelta,
) -> str:
    started = time.monotonic()
    start, end = window_for(alert, before, after)

    groups = await asyncio.gather(*(_collect(c, alert, start, end) for c in collectors))
    evidence = [ev for group in groups for ev in group]

    prompt = redact(build_prompt(alert, evidence))
    REDACTED.inc(prompt.masked)

    body, note, result = "", "", "ok"
    if not any(ev.ok for ev in evidence):
        body, result = "Ни один источник не ответил, разбирать нечего. Сырые ошибки источников ниже.", "no_data"
    else:
        try:
            t0 = time.monotonic()
            answer = await reasoner.ask(system_prompt(), prompt)
            took = time.monotonic() - t0
            LLM_SECONDS.observe(took)
            LLM_TOKENS.labels("prompt").inc(answer.prompt_tokens)
            LLM_TOKENS.labels("completion").inc(answer.completion_tokens)
            body = answer.text
            note = (
                f"модель {reasoner.model}, запрос {PROMPT_VERSION}, {took:.0f} с, "
                f"токены {answer.prompt_tokens}+{answer.completion_tokens}"
            )
        except Exception as exc:  # модель недоступна: отдаём собранное как есть
            log.warning("модель недоступна: %s", exc)
            body = f"Модель не ответила ({type(exc).__name__}). Вывода нет, собранные данные ниже."
            result = "llm_failed"
    INVESTIGATIONS.labels(result).inc()

    labels = ", ".join(f"{k}={v}" for k, v in alert.labels.items() if k != "alertname")
    lines = [
        f"Разбор алерта {alert.name} ({labels})",
        f"Сработал {alert.starts_at:%H:%M:%S} UTC, окно {start:%H:%M}..{end:%H:%M}",
        "",
        body,
        "",
    ]
    if result != "ok":
        lines += [prompt.text, ""]
    stats = ", ".join(
        f"{ev.source}: " + ", ".join(f"{k}={v}" for k, v in ev.stats.items()) for ev in evidence if ev.stats
    )
    total = f"всего {time.monotonic() - started:.0f} с"
    footer = [p for p in (stats, f"замаскировано значений: {prompt.masked}", note, total) if p]
    lines.append("Собрано: " + "; ".join(footer))
    report = "\n".join(lines)

    await asyncio.gather(*(_notify(n, alert.name, report) for n in notifiers))
    return report

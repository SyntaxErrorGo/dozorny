"""Расследование одного алерта: собрать, замаскировать, спросить модель, проверить ответ."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from prometheus_client import Counter, Histogram

from ..ports import Collector, Reasoner
from ..redact import join, redact
from . import diagnosis as dx
from .incident import SOURCE, merge_labels, related_evidence
from .models import Alert, Diagnosis, Evidence, Outcome, Playbook, pick_playbook
from .prompt import PROMPT_VERSION, data_block, guidance_block, system_prompt
from .report import chosen_checks, render

log = logging.getLogger("dozorny")

INVESTIGATIONS = Counter("dozorny_investigations_total", "Расследования по итогу", ["result"])
SOURCE_ERRORS = Counter("dozorny_source_errors_total", "Ошибки источников", ["source"])
LLM_SECONDS = Histogram("dozorny_llm_seconds", "Время ответа модели", buckets=(1, 5, 15, 30, 60, 120, 300, 600))
LLM_TOKENS = Counter("dozorny_llm_tokens_total", "Токены модели", ["kind"])
REDACTED = Counter("dozorny_redacted_total", "Замаскированные значения")
CLAIMS = Counter("dozorny_claims_total", "Цитаты модели по итогу проверки", ["verified"])


async def _collect(collector: Collector, alert: Alert, start: datetime, end: datetime) -> list[Evidence]:
    try:
        return await collector.collect(alert, start, end)
    except Exception as exc:  # источник недоступен: расследование всё равно продолжается
        SOURCE_ERRORS.labels(collector.name).inc()
        log.warning("источник %s недоступен: %s", collector.name, exc)
        text = f"недоступен: {type(exc).__name__}: {exc}"
        return [Evidence(collector.name, f"Источник {collector.name}", text, ok=False)]


def window_for(
    alert: Alert, before: timedelta, after: timedelta, now: datetime | None = None
) -> tuple[datetime, datetime]:
    start = alert.starts_at - before
    end = min(now or datetime.now(UTC), alert.starts_at + after)
    if end <= start:
        end = alert.starts_at
    return start, end


async def collect_evidence(
    alert: Alert, collectors: Sequence[Collector], start: datetime, end: datetime
) -> list[Evidence]:
    groups = await asyncio.gather(*(_collect(c, alert, start, end) for c in collectors))
    return [ev for group in groups for ev in group]


async def investigate(
    alert: Alert,
    *,
    collectors: Sequence[Collector],
    reasoner: Reasoner,
    playbooks: Sequence[Playbook] = (),
    before: timedelta,
    after: timedelta,
    system_context: str = "",
    related: Sequence[Alert] = (),
    history: Sequence[str] = (),
    extra: Callable[[datetime, datetime], Sequence[Evidence]] | None = None,
    needs: Sequence[str] = (),
    foreign_jobs: Sequence[str] = (),
) -> Outcome:
    """related: алерты того же инцидента. Они добавляют метки для сбора данных и идут в выжимку списком.

    extra: что dozorny знает сам, без похода в источники, например изменения в системе за окно.
    needs: от кого зависит сервис, о котором алерт. Источники смотрят и на них: причина часто у соседа.
    foreign_jobs: job мониторинга, которые по карте принадлежат другим частям системы: их данные сюда не берутся.
    """
    start, end = window_for(alert, before, after)
    log.info(
        "шаг 3/7 собираю данные за окно %s..%s UTC из источников: %s",
        f"{start:%H:%M:%S}",
        f"{end:%H:%M:%S}",
        ", ".join(c.name for c in collectors) or "нет ни одного",
    )
    asked = merge_labels(alert, related)
    if needs:
        # служебная метка для источников. В данные для модели и в базу она не попадает: там остаётся сам алерт
        asked = replace(asked, labels={**asked.labels, "__needs": ",".join(needs)})
    if foreign_jobs:
        asked = replace(asked, labels={**asked.labels, "__not_jobs": ",".join(foreign_jobs)})
    evidence = await collect_evidence(asked, collectors, start, end)
    for ev in evidence:
        stats = ", ".join(f"{k}={v}" for k, v in ev.stats.items()) or "без счётчиков"
        log.info("        %s: «%s» %s", ev.source, ev.title, stats if ev.ok else "НЕ ОТВЕТИЛ")
    neighbours = related_evidence(alert, related)
    if neighbours is not None:
        evidence.insert(0, neighbours)
    for own in extra(start, end) if extra else ():
        # в начало: изменение перед аварией чаще всего и есть причина, а модель сильнее смотрит на первые строки
        evidence.insert(0, own)
        log.info("        %s: «%s» %s", own.source, own.title, ", ".join(f"{k}={v}" for k, v in own.stats.items()))
    return await reason(
        alert,
        evidence,
        start=start,
        end=end,
        reasoner=reasoner,
        playbooks=playbooks,
        system_context=system_context,
        history=history,
    )


async def reason(
    alert: Alert,
    evidence: list[Evidence],
    *,
    start: datetime,
    end: datetime,
    reasoner: Reasoner,
    playbooks: Sequence[Playbook] = (),
    system_context: str = "",
    history: Sequence[str] = (),
) -> Outcome:
    """Вторая половина расследования: от собранных данных до отчёта.

    Вынесена отдельно, чтобы тот же разбор можно было повторить на сохранённых данных
    с другой моделью или другим текстом запроса.
    """
    started = time.monotonic()
    playbook = pick_playbook(list(playbooks), alert)
    if playbook is not None:
        playbook = playbook.for_alert(alert)

    # Маскируем всё, что уйдёт в модель, включая текст плейбука: его пишет человек, и туда тоже попадают пароли.
    data = redact(data_block(alert, evidence))
    # Справка идёт первой, данные последними: так модель реже путает список проверок с данными.
    prompt = join(redact(guidance_block(playbook, system_context)), data)
    masked = prompt.masked
    REDACTED.inc(masked)
    log.info(
        "шаг 4/7 выжимка готова: %s символов, спрятано секретов: %s, плейбук: %s",
        len(prompt.text),
        masked,
        playbook.name if playbook else "нет",
    )

    diagnosis: Diagnosis | None = None
    fallback, note, result = "", "", "ok"
    prompt_tokens = completion_tokens = 0
    llm_seconds = 0.0
    asked = answered = ""
    if not evidence:
        fallback = (
            "Для этого алерта в конфиге нет ни одного подходящего запроса: всем источникам нужны метки, "
            "которых у алерта нет. Добавь запросы, которые опираются на его метки."
        )
        result = "no_data"
    elif not any(ev.ok for ev in evidence if ev.source != SOURCE):
        fallback, result = "Ни один источник не ответил, разбирать нечего. Ошибки источников ниже.", "no_data"
    else:
        try:
            asked = f"{system_prompt()}\n\n{prompt.text}"
            t0 = time.monotonic()
            log.info("шаг 5/7 спрашиваю модель %s, запрос %s", reasoner.model, PROMPT_VERSION)
            answer = await reasoner.ask(system_prompt(), prompt, dx.SCHEMA)
            # ответ модели повторяет куски данных, а иногда и то, чего в данных не было: маскируем и его
            answered = redact(answer.text).text
            llm_seconds = time.monotonic() - t0
            prompt_tokens, completion_tokens = answer.prompt_tokens, answer.completion_tokens
            LLM_SECONDS.observe(llm_seconds)
            LLM_TOKENS.labels("prompt").inc(prompt_tokens)
            LLM_TOKENS.labels("completion").inc(completion_tokens)
            note = (
                f"модель {reasoner.model}, запрос {PROMPT_VERSION}, {llm_seconds:.0f} с, "
                f"токены {prompt_tokens}+{completion_tokens}"
            )
            diagnosis = dx.parse(answer.text, data.text, len(playbook.checks) if playbook else 0)
            if diagnosis is None:
                result = "unparsed"
                fallback = (
                    "Модель ответила не в том формате, проверить её вывод нельзя. Её ответ как есть:\n"
                    + redact(answer.text).text
                    + "\n\nСобранные данные:"
                )
            else:
                log.info(
                    "        модель ответила за %.0f с (токены %s+%s): %s",
                    llm_seconds,
                    prompt_tokens,
                    completion_tokens,
                    diagnosis.cause,
                )
                log.info("шаг 6/7 проверяю цитаты модели по собранным данным")
                for claim in diagnosis.evidence:
                    CLAIMS.labels(str(claim.verified).lower()).inc()
                    mark = "найдена" if claim.verified else f"НЕ НАЙДЕНА ({claim.note or 'нет в данных'})"
                    log.info("        цитата %s: %s", mark, claim.quote[:120])
        except Exception as exc:  # модель недоступна: отдаём собранное как есть
            log.warning("модель недоступна: %s", exc)
            fallback = f"Модель не ответила ({type(exc).__name__}). Вывода нет, собранные данные ниже."
            result = "llm_failed"
    INVESTIGATIONS.labels(result).inc()

    total = f"всего {time.monotonic() - started:.0f} с"
    report = render(
        alert,
        start=start,
        end=end,
        diagnosis=diagnosis,
        playbook=playbook,
        fallback=fallback,
        raw_data=data.text,
        evidence=evidence,
        masked=masked,
        note="; ".join(p for p in (note, total) if p),
        history=history,
    )
    return Outcome(
        result=result,
        report=report,
        evidence=evidence,
        diagnosis=diagnosis,
        window_start=start,
        window_end=end,
        playbook=playbook.name if playbook else None,
        model=reasoner.model,
        prompt_version=PROMPT_VERSION,
        masked=masked,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        llm_seconds=llm_seconds,
        checks=chosen_checks(diagnosis, playbook),
        prompt=asked,
        answer=answered,
    )

"""Измерение качества: записанные сценарии поломок прогоняются через модель, ответы сверяются с ожиданиями.

Оценка здесь грубая и честная: по ключевым словам. Она отвечает на вопрос «назвала ли модель
нужную причину и нашла ли нужную строку», но не понимает смысл. Точная оценка это отметки
дежурных в таблице feedback.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from .core.models import Alert, Evidence, Outcome, Playbook, pick_playbook
from .core.pipeline import reason
from .core.prompt import PROMPT_VERSION
from .ports import Reasoner


@dataclass(frozen=True)
class Expect:
    cause_all: tuple[tuple[str, ...], ...] = ()  # в причине должно встретиться хотя бы одно слово из каждой группы
    cause_none: tuple[str, ...] = ()  # этих слов в причине быть не должно: модель винит не то
    evidence_any: tuple[str, ...] = ()  # хотя бы одна подтверждённая цитата содержит одну из этих строк
    checks_any: tuple[str, ...] = ()  # среди выбранных проверок есть хотя бы одна из этих


@dataclass(frozen=True)
class Case:
    """Данные одного сценария, записанные со стенда."""

    alert: Alert
    evidence: list[Evidence]
    start: datetime
    end: datetime


@dataclass(frozen=True)
class Scenario:
    name: str
    title: str
    story: str
    alert_name: str
    expect: Expect
    case: Case | None  # None, пока сценарий не записан
    # Сценарий записан в режиме без конфига, где плейбуков нет. Мерить его надо так же: плейбук стенда
    # рассказывает модели про базу данных и уводит её от того, что написано в данных.
    bare: bool = False


@dataclass(frozen=True)
class Grade:
    result: str
    cause_ok: bool
    evidence_ok: bool
    checks_ok: bool | None  # None, если у сценария нет ожиданий по проверкам
    quotes_verified: int
    quotes_total: int
    seconds: float

    @property
    def correct(self) -> bool:
        return self.cause_ok and self.evidence_ok


def _norm(text: str) -> str:
    return " ".join(text.lower().replace("ё", "е").split())


def grade(outcome: Outcome, playbook: Playbook | None, expect: Expect, seconds: float = 0.0) -> Grade:
    d = outcome.diagnosis
    if d is None:
        return Grade(outcome.result, False, False, False if expect.checks_any else None, 0, 0, seconds)
    cause = _norm(d.cause)
    cause_ok = all(any(_norm(word) in cause for word in group) for group in expect.cause_all) and not any(
        _norm(word) in cause for word in expect.cause_none
    )
    verified = [_norm(c.quote) for c in d.evidence if c.verified]
    evidence_ok = not expect.evidence_any or any(_norm(s) in q for q in verified for s in expect.evidence_any)
    checks_ok: bool | None = None
    if expect.checks_any:
        chosen = {playbook.checks[n - 1].title for n in d.checks} if playbook else set()
        checks_ok = bool(chosen & set(expect.checks_any))
    return Grade(outcome.result, cause_ok, evidence_ok, checks_ok, len(verified), len(d.evidence), seconds)


# --- запись и чтение сценариев ---


def case_to_json(alert: Alert, evidence: list[Evidence], start: datetime, end: datetime) -> str:
    data = {
        "alert": {
            "name": alert.name,
            "status": alert.status,
            "labels": alert.labels,
            "annotations": alert.annotations,
            "starts_at": alert.starts_at.isoformat(),
            "fingerprint": alert.fingerprint,
        },
        "window_start": start.isoformat(),
        "window_end": end.isoformat(),
        "evidence": [
            {"source": e.source, "title": e.title, "text": e.text, "stats": e.stats, "ok": e.ok} for e in evidence
        ],
    }
    return json.dumps(data, ensure_ascii=False, indent=2)


def case_from_json(text: str) -> Case:
    raw = json.loads(text)
    a = raw["alert"]
    alert = Alert(
        a["name"], a["status"], a["labels"], a["annotations"], datetime.fromisoformat(a["starts_at"]), a["fingerprint"]
    )
    evidence = [Evidence(e["source"], e["title"], e["text"], e["stats"], e["ok"]) for e in raw["evidence"]]
    return Case(alert, evidence, datetime.fromisoformat(raw["window_start"]), datetime.fromisoformat(raw["window_end"]))


def _expect(raw: dict[str, Any]) -> Expect:
    return Expect(
        cause_all=tuple(tuple(str(w) for w in group) for group in raw.get("cause_all") or ()),
        cause_none=tuple(str(w) for w in raw.get("cause_none") or ()),
        evidence_any=tuple(str(s) for s in raw.get("evidence_any") or ()),
        checks_any=tuple(str(s) for s in raw.get("checks_any") or ()),
    )


def load_scenarios(root: Path) -> list[Scenario]:
    scenarios = []
    for folder in sorted(p for p in root.iterdir() if (p / "scenario.yaml").is_file()):
        meta = yaml.safe_load((folder / "scenario.yaml").read_text(encoding="utf-8"))
        case_file = folder / "case.json"
        scenarios.append(
            Scenario(
                name=folder.name,
                title=str(meta["title"]),
                story=str(meta.get("story", "")),
                alert_name=str(meta["alert"]),
                expect=_expect(meta.get("expect") or {}),
                case=case_from_json(case_file.read_text(encoding="utf-8")) if case_file.is_file() else None,
                bare=meta.get("playbooks") is False,
            )
        )
    return scenarios


# --- прогон ---


async def run(
    scenarios: Sequence[Scenario],
    reasoner: Reasoner,
    playbooks: Sequence[Playbook],
    times: int,
    progress: Callable[[str], None] = lambda _: None,
) -> dict[str, list[Grade]]:
    results: dict[str, list[Grade]] = {}
    for sc in scenarios:
        if sc.case is None:
            progress(f"{sc.name}: не записан, пропускаю")
            continue
        used: Sequence[Playbook] = () if sc.bare else playbooks
        playbook = pick_playbook(list(used), sc.case.alert)
        if playbook is not None:
            playbook = playbook.for_alert(sc.case.alert)
        grades = []
        for i in range(1, times + 1):
            t0 = time.monotonic()
            outcome = await reason(
                sc.case.alert,
                sc.case.evidence,
                start=sc.case.start,
                end=sc.case.end,
                reasoner=reasoner,
                playbooks=used,
            )
            g = grade(outcome, playbook, sc.expect, time.monotonic() - t0)
            grades.append(g)
            cause = outcome.diagnosis.cause if outcome.diagnosis else outcome.result
            progress(f"{sc.name} {i}/{times}: {'верно' if g.correct else 'НЕВЕРНО'} | {cause}")
        results[sc.name] = grades
    return results


def table(scenarios: Sequence[Scenario], results: dict[str, list[Grade]], model: str) -> str:
    """Таблица результатов в Markdown."""
    rows = [
        f"Модель `{model}`, запрос `{PROMPT_VERSION}`.",
        "",
        "| Сценарий | Верная причина и цитата | Нужная проверка выбрана | Цитат подтверждено | Среднее время |",
        "|---|---|---|---|---|",
    ]
    all_grades: list[Grade] = []
    for sc in scenarios:
        grades = results.get(sc.name)
        if not grades:
            continue
        all_grades += grades
        n = len(grades)
        with_checks = [g for g in grades if g.checks_ok is not None]
        checks = f"{sum(bool(g.checks_ok) for g in with_checks)} из {len(with_checks)}" if with_checks else "нет"
        verified, total = sum(g.quotes_verified for g in grades), sum(g.quotes_total for g in grades)
        seconds = sum(g.seconds for g in grades) / n
        correct = sum(g.correct for g in grades)
        rows.append(f"| {sc.title} | {correct} из {n} | {checks} | {verified} из {total} | {seconds:.0f} с |")
    if all_grades:
        n, ok = len(all_grades), sum(g.correct for g in all_grades)
        rows += ["", f"Итого верных разборов: {ok} из {n} ({100 * ok / n:.0f}%)."]
        broken = sum(g.result != "ok" for g in all_grades)
        if broken:
            rows.append(f"Ответов не в формате или без ответа модели: {broken}.")
    return "\n".join(rows)

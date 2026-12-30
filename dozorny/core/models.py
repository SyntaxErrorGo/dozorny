"""Модели ядра. Здесь нет ничего про конкретные системы мониторинга, логов или модели."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime
from string import Template
from typing import Any


@dataclass(frozen=True)
class Alert:
    """Алерт любой системы, приведённый к одному виду."""

    name: str
    status: str
    labels: dict[str, str]
    annotations: dict[str, str]
    starts_at: datetime
    fingerprint: str

    def render(self, template: str) -> str:
        """Подставляет метки алерта: $job, $instance и так далее. Неизвестные оставляет как есть."""
        return Template(template).safe_substitute(self.labels)

    def subject_values(self) -> list[str]:
        """Имена того, о ком алерт, от точного к общему: под, сервис, job, хост. По ним ищутся его логи."""
        found: list[str] = []
        for key in ("pod", "container", "deployment", "statefulset", "daemonset", "service", "app", "job", "host"):
            value = self.labels.get(key, "")
            if value and value not in found:
                found.append(value)
        instance = self.labels.get("instance", "").split(":")[0]  # у instance часто дописан порт
        if instance and instance not in found:
            found.append(instance)
        return found

    def missing_labels(self, template: str) -> list[str]:
        """Каких меток, упомянутых в шаблоне, у алерта нет.

        Запрос с такими метками выполнять бессмысленно: у алерта про под нет метки job,
        у алерта про сервис нет метки pod. Источники такие запросы пропускают.
        """
        return [name for name in Template(template).get_identifiers() if name not in self.labels]


@dataclass
class Evidence:
    """Кусок данных от одного источника, уже сжатый до текста для модели."""

    source: str
    title: str
    text: str
    stats: dict[str, int] = field(default_factory=dict)
    ok: bool = True


@dataclass(frozen=True)
class Redacted:
    """Текст после маскирования. Модель принимает только этот тип, сырую строку ей передать нельзя.

    Создаётся единственной функцией: dozorny.redact.redact.
    """

    text: str
    masked: int


@dataclass(frozen=True)
class Answer:
    text: str
    prompt_tokens: int = 0
    completion_tokens: int = 0


@dataclass(frozen=True)
class Check:
    """Проверка, которую написал человек. Модель может только выбрать её, но не сочинить."""

    title: str
    command: str


@dataclass(frozen=True)
class Playbook:
    """Что известно об окружении алерта и что по нему стоит проверить."""

    name: str
    match: dict[str, str] = field(default_factory=dict)
    context: str = ""
    checks: tuple[Check, ...] = ()

    def matches(self, alert: Alert) -> bool:
        return all(alert.labels.get(k) == v for k, v in self.match.items())

    def for_alert(self, alert: Alert) -> Playbook:
        """Плейбук под конкретный алерт: в команды подставлены его метки ($pod, $deployment),
        а проверки, которым нужных меток не хватает, убраны. Нумерация дальше идёт по этому списку."""
        checks = tuple(
            Check(alert.render(c.title), alert.render(c.command))
            for c in self.checks
            if not alert.missing_labels(c.title + " " + c.command)
        )
        return replace(self, checks=checks)


def pick_playbook(playbooks: tuple[Playbook, ...] | list[Playbook], alert: Alert) -> Playbook | None:
    """Первый подходящий. Плейбук с пустым match подходит любому алерту, его ставят последним."""
    return next((p for p in playbooks if p.matches(alert)), None)


@dataclass(frozen=True)
class Claim:
    """Утверждение модели и цитата, которой она его подкрепила."""

    claim: str
    quote: str
    verified: bool
    note: str = ""


@dataclass(frozen=True)
class Diagnosis:
    cause: str
    evidence: tuple[Claim, ...]
    checks: tuple[int, ...]  # номера проверок из плейбука, с единицы
    confidence: str  # low, medium, high
    confidence_reason: str


@dataclass
class Outcome:
    """Итог одного расследования: всё, что нужно сохранить и показать."""

    result: str  # ok, unparsed, llm_failed, no_data
    report: str
    evidence: list[Evidence]
    diagnosis: Diagnosis | None
    window_start: datetime
    window_end: datetime
    playbook: str | None
    model: str
    prompt_version: str
    masked: int
    prompt_tokens: int = 0
    completion_tokens: int = 0
    llm_seconds: float = 0.0
    checks: list[Check] = field(default_factory=list)  # проверки, попавшие в отчёт, уже с подставленными метками
    # Что ушло в модель и что она ответила, оба текста после маскирования. Без них не понять, почему вывод такой.
    prompt: str = ""
    answer: str = ""


@dataclass(frozen=True)
class Press:
    """Кто-то нажал «Взял» в канале."""

    investigation_id: int
    who: str
    ref: Any = None  # что нужно самому каналу, чтобы ответить именно на это нажатие


@dataclass(frozen=True)
class Waiting:
    """Расследование, отчёт по которому ушёл дежурным, но его никто не взял."""

    investigation_id: int
    title: str
    minutes: int

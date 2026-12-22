"""Модели ядра. Здесь нет ничего про конкретные системы мониторинга, логов или модели."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from string import Template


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

"""Интерфейсы, через которые ядро общается с внешним миром.

Адаптер это один файл в dozorny/adapters, который реализует один из этих интерфейсов.
Ядро знает только про интерфейсы и никогда не импортирует адаптеры.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Protocol

from .core.models import Alert, Answer, Evidence, Redacted


class Intake(Protocol):
    """Превращает тело вебхука конкретной системы в список алертов."""

    name: str

    def parse(self, payload: dict[str, Any]) -> list[Alert]: ...


class Collector(Protocol):
    """Собирает данные из одного источника за окно и возвращает их уже сжатыми."""

    name: str

    async def collect(self, alert: Alert, start: datetime, end: datetime) -> list[Evidence]: ...


class Reasoner(Protocol):
    """Языковая модель. Принимает только замаскированный текст."""

    model: str

    async def ask(self, system: str, prompt: Redacted) -> Answer: ...


class Notifier(Protocol):
    """Доставляет готовый отчёт человеку."""

    name: str

    async def send(self, title: str, text: str) -> None: ...

"""Интерфейсы, через которые ядро общается с внешним миром.

Адаптер это один файл в dozorny/adapters, который реализует один из этих интерфейсов.
Ядро знает только про интерфейсы и никогда не импортирует адаптеры.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Protocol

from .core.models import Alert, Answer, Evidence, Outcome, Redacted
from .core.sysmap import SystemMap


class Intake(Protocol):
    """Превращает тело вебхука конкретной системы в список алертов."""

    name: str

    def parse(self, payload: dict[str, Any]) -> list[Alert]: ...


class Collector(Protocol):
    """Собирает данные из одного источника за окно и возвращает их уже сжатыми."""

    name: str

    async def collect(self, alert: Alert, start: datetime, end: datetime) -> list[Evidence]: ...


class Discoverer(Protocol):
    """Источник, который умеет осмотреться и дополнить карту системы."""

    name: str

    async def discover(self, system_map: SystemMap) -> None: ...


class Reasoner(Protocol):
    """Языковая модель. Принимает только замаскированный текст."""

    model: str

    async def ask(self, system: str, prompt: Redacted, schema: dict[str, Any] | None = None) -> Answer: ...


class Notifier(Protocol):
    """Доставляет готовый отчёт человеку."""

    name: str

    async def send(self, title: str, text: str) -> None: ...


class Store(Protocol):
    """Хранилище расследований. Оно же очередь: алерт не теряется при перезапуске."""

    def enqueue(self, alert: Alert, now: datetime) -> int: ...

    def last_seen(self, fingerprint: str) -> datetime | None: ...

    def claim(self, now: datetime) -> tuple[int, Alert] | None:
        """Берёт самое старое расследование из очереди и помечает его как выполняемое."""
        ...

    def complete(self, investigation_id: int, outcome: Outcome, now: datetime) -> None: ...

    def fail(self, investigation_id: int, error: str, now: datetime) -> None: ...

    def recover(self, max_attempts: int, now: datetime) -> tuple[int, int]:
        """После перезапуска: зависшие расследования обратно в очередь. Возвращает (возвращено, брошено)."""
        ...

    def purge(self, before: datetime) -> int: ...

    def get(self, investigation_id: int) -> dict[str, Any] | None: ...

    def load(self, investigation_id: int) -> tuple[Alert, list[Evidence], datetime, datetime] | None:
        """Алерт, сохранённая выжимка и окно: всё, чтобы повторить разбор без похода в источники."""
        ...

    def recent(self, limit: int) -> list[dict[str, Any]]: ...

    def save_map(self, data: dict[str, Any], now: datetime) -> None: ...

    def latest_map(self) -> dict[str, Any] | None: ...

    def add_feedback(self, investigation_id: int, verdict: str, comment: str, author: str, now: datetime) -> bool: ...

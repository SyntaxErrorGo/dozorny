"""Интерфейсы, через которые ядро общается с внешним миром.

Адаптер это один файл в dozorny/adapters, который реализует один из этих интерфейсов.
Ядро знает только про интерфейсы и никогда не импортирует адаптеры.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any, Protocol, runtime_checkable

from .core.models import Alert, Answer, Evidence, Outcome, Press, Redacted, Waiting
from .core.sysmap import SystemMap


class Intake(Protocol):
    """Превращает тело вебхука конкретной системы в список алертов."""

    name: str

    def parse(self, payload: dict[str, Any]) -> list[Alert]: ...


class AlertFeed(Protocol):
    """Источник, у которого dozorny сам спрашивает, какие алерты сейчас горят."""

    name: str

    async def firing(self) -> list[Alert]: ...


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


@runtime_checkable
class Pager(Protocol):
    """Канал, в котором дежурный может ответить «взял». Отчёт уходит туда с кнопкой, нажатия канал забирает сам."""

    name: str

    async def send(self, title: str, text: str) -> None: ...

    async def page(self, investigation_id: int, title: str, text: str) -> None:
        """Отчёт с кнопкой «Взял»."""
        ...

    async def presses(self) -> list[Press]:
        """Ждёт нажатий и возвращает их. Может ждать долго: это и есть опрос канала."""
        ...

    async def answer(self, press: Press, popup: str, by: str = "", announce: str = "") -> None:
        """Отвечает на нажатие: popup видит нажавший, by встаёт на место кнопки, announce уходит в чат всем."""
        ...

    async def taken(self, investigation_id: int, title: str, who: str) -> None:
        """Сообщает в канал, что расследование взяли в другом месте, например в интерфейсе."""
        ...

    async def remind(self, waiting: Sequence[Waiting], escalate: bool) -> None:
        """Напоминает о расследованиях, которые никто не взял. escalate: напоминали уже не раз, зовём старших."""
        ...


class Store(Protocol):
    """Хранилище расследований. Оно же очередь: алерт не теряется при перезапуске."""

    def enqueue(self, alert: Alert, now: datetime, group_key: str | None = None, merged_into: int | None = None) -> int:
        """Кладёт алерт в очередь. merged_into: номер идущего расследования, к которому он опоздал."""
        ...

    def open_incident(self, group_key: str, since: datetime) -> int | None:
        """Расследование с тем же ключом склейки, начатое не раньше since и уже взятое в работу."""
        ...

    def claim_late(self, now: datetime) -> tuple[int, Alert, int] | None:
        """Берёт опоздавший алерт: его номер, сам алерт и номер расследования, к которому он присоединён."""
        ...

    def last_seen(self, fingerprint: str) -> datetime | None: ...

    def claim(self, now: datetime, hold: timedelta = timedelta(0)) -> tuple[int, Alert, list[Alert]] | None:
        """Берёт самое старое расследование из очереди и помечает его как выполняемое.

        hold: сколько алерт должен пролежать в очереди, чтобы успели прийти соседние.
        Третьим возвращаются алерты с тем же ключом склейки: они разбираются вместе с первым.
        """
        ...

    def next_due(self) -> datetime | None:
        """Когда пришёл самый старый алерт из тех, что ждут очереди."""
        ...

    def history(
        self, fingerprint: str, before_id: int, since: datetime, limit: int
    ) -> tuple[int, list[dict[str, Any]]]:
        """Прошлые расследования по такому же алерту: сколько их было и несколько последних."""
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

    def note_link(self, source: str, target: str, port: str, example: str, now: datetime) -> None:
        """Запоминает, что сервис source обращается к target: это видно по строке example из его логов."""
        ...

    def links(self) -> list[dict[str, Any]]: ...

    def note_change(self, at: datetime, namespace: str, name: str, text: str) -> None:
        """Запоминает изменение в системе: что случилось с сервисом и когда."""
        ...

    def changes(
        self,
        since: datetime,
        until: datetime | None = None,
        limit: int = 200,
        service: tuple[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        """Последние изменения за промежуток, от старых к новым. service: группа и имя, если нужен один сервис."""
        ...

    def mark_paged(self, investigation_id: int, now: datetime) -> None:
        """Отчёт ушёл дежурным с кнопкой «Взял»: с этого момента идёт отсчёт до напоминания."""
        ...

    def acknowledge(self, investigation_id: int, who: str, via: str, now: datetime) -> dict[str, Any] | None:
        """Отмечает, кто взял расследование. Первый остаётся первым.

        Возвращает by, at, via, alert_name и fresh: правда, если взял именно этот вызов. None, если расследования нет.
        """
        ...

    def untaken(self, limit: int = 50) -> list[dict[str, Any]]:
        """Расследования, которые ушли дежурным, но их никто не взял, а алерт не погас. От старых к новым."""
        ...

    def note_reminders(self, investigation_ids: Sequence[int], now: datetime) -> None: ...

    def settle(self, fingerprint: str, now: datetime) -> int:
        """Алерт погас: о расследованиях по нему больше не напоминаем. Возвращает, сколько отмечено."""
        ...

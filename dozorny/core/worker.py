"""Обработчик очереди: принимает алерты, по одному расследует, сохраняет и рассылает отчёты."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from prometheus_client import Counter

from ..ports import Collector, Notifier, Reasoner, Store
from ..redact import redact
from .models import Alert, Playbook
from .pipeline import investigate
from .policy import decide
from .sysmap import SystemMap

log = logging.getLogger("dozorny")

NOTIFY_ERRORS = Counter("dozorny_notify_errors_total", "Ошибки доставки отчёта", ["notifier"])
CRASHES = Counter("dozorny_investigation_crashes_total", "Расследования, упавшие с ошибкой в коде")

MAX_ATTEMPTS = 3  # после стольких перезапусков посреди расследования алерт считается ядовитым
IDLE_POLL_S = 30
PURGE_EVERY = timedelta(hours=24)


def _utcnow() -> datetime:
    return datetime.now(UTC)


class Worker:
    def __init__(
        self,
        *,
        store: Store,
        collectors: Sequence[Collector],
        reasoner: Reasoner,
        notifiers: Sequence[Notifier],
        playbooks: Sequence[Playbook] = (),
        before: timedelta,
        after: timedelta,
        cooldown: timedelta,
        retention: timedelta = timedelta(days=90),
        clock: Callable[[], datetime] = _utcnow,
    ):
        self.store = store
        self.collectors = collectors
        self.reasoner = reasoner
        self.notifiers = notifiers
        self.playbooks = playbooks
        self.before = before
        self.after = after
        self.cooldown = cooldown
        self.retention = retention
        self._clock = clock
        self._wake = asyncio.Event()
        self._last_purge: datetime | None = None

    def submit(self, alert: Alert) -> str:
        """Решает, брать ли алерт, и кладёт его в очередь. Возвращает accepted, resolved или cooldown."""
        now = self._clock()
        decision = decide(alert, self.store.last_seen(alert.fingerprint), now, self.cooldown)
        if decision == "accepted":
            # аннотации пишет человек, в них бывают секреты; метки храним как есть, они нужны для запросов
            safe = replace(alert, annotations={k: redact(v).text for k, v in alert.annotations.items()})
            self.store.enqueue(safe, now)
            self._wake.set()
        return decision

    def _system_context(self, alert: Alert) -> str:
        """Описание namespace алерта из последней карты системы. Пусто, если осмотра ещё не было."""
        namespace = alert.labels.get("namespace")
        raw = self.store.latest_map() if namespace else None
        return SystemMap.from_json(raw).describe(namespace) if raw and namespace else ""

    async def _notify(self, notifier: Notifier, title: str, text: str) -> None:
        try:
            await notifier.send(title, text)
        except Exception as exc:  # один канал не должен мешать остальным
            NOTIFY_ERRORS.labels(notifier.name).inc()
            log.error("канал %s не доставил отчёт: %s", notifier.name, exc)

    async def run_once(self) -> bool:
        """Обрабатывает одно расследование. False, если очередь пуста."""
        claimed = self.store.claim(self._clock())
        if claimed is None:
            return False
        investigation_id, alert = claimed
        try:
            outcome = await investigate(
                alert,
                collectors=self.collectors,
                reasoner=self.reasoner,
                playbooks=self.playbooks,
                before=self.before,
                after=self.after,
                system_context=self._system_context(alert),
            )
            outcome.report += f"\nРасследование №{investigation_id}"
            self.store.complete(investigation_id, outcome, self._clock())
        except Exception as exc:  # ошибка в нашем коде: помечаем и идём дальше, очередь не должна встать
            CRASHES.inc()
            log.exception("расследование №%s (%s) упало", investigation_id, alert.name)
            self.store.fail(investigation_id, f"{type(exc).__name__}: {exc}", self._clock())
            return True
        await asyncio.gather(*(self._notify(n, alert.name, outcome.report) for n in self.notifiers))
        return True

    def _housekeeping(self) -> None:
        now = self._clock()
        if self._last_purge is None or now - self._last_purge >= PURGE_EVERY:
            removed = self.store.purge(now - self.retention)
            self._last_purge = now
            if removed:
                log.info("удалено старых расследований: %s", removed)

    async def run_forever(self) -> None:
        requeued, dropped = self.store.recover(MAX_ATTEMPTS, self._clock())
        if requeued or dropped:
            log.warning("после перезапуска: возвращено в очередь %s, брошено %s", requeued, dropped)
        while True:
            self._wake.clear()
            while await self.run_once():
                pass
            self._housekeeping()
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=IDLE_POLL_S)
            except TimeoutError:
                continue

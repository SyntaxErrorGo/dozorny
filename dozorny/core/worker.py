"""Обработчик очереди: принимает алерты, по одному расследует, сохраняет и рассылает отчёты."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from prometheus_client import Counter

from ..ports import Collector, Notifier, Pager, Reasoner, Store
from ..redact import redact
from . import changes, links
from .incident import PastCase, group_key, history_lines, late_note
from .models import Alert, Evidence, Playbook
from .pipeline import investigate
from .policy import decide

log = logging.getLogger("dozorny")

MERGED = Counter("dozorny_alerts_merged_total", "Алерты, разобранные вместе с другим алертом того же инцидента")
NOTIFY_ERRORS = Counter("dozorny_notify_errors_total", "Ошибки доставки отчёта", ["notifier"])
CRASHES = Counter("dozorny_investigation_crashes_total", "Расследования, упавшие с ошибкой в коде")

MAX_ATTEMPTS = 3  # после стольких перезапусков посреди расследования алерт считается ядовитым
IDLE_POLL_S = 30
PURGE_EVERY = timedelta(hours=24)
HISTORY_DAYS = 30  # за сколько дней искать прошлые случаи по такому же алерту
HISTORY_SHOWN = 3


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
        group_wait: timedelta = timedelta(0),
        group_by: Sequence[str] = (),
        group_join: timedelta = timedelta(0),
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
        # Сколько алерт ждёт соседей перед разбором и по каким меткам их узнаёт. Ноль или пусто: склейки нет.
        self.group_wait = group_wait
        self.group_by = tuple(group_by)
        # Сколько после начала расследования опоздавший сосед ещё присоединяется к нему, а не разбирается заново.
        self.group_join = group_join
        self._clock = clock
        self._wake = asyncio.Event()
        self._last_purge: datetime | None = None

    def submit(self, alert: Alert) -> str:
        """Решает, брать ли алерт, и кладёт его в очередь. Возвращает accepted, joined, resolved или cooldown.

        joined: разбор той же поломки уже идёт или только что закончился, второго отчёта не будет.
        """
        now = self._clock()
        decision = decide(alert, self.store.last_seen(alert.fingerprint), now, self.cooldown)
        if decision == "accepted":
            # аннотации пишет человек, в них бывают секреты; метки храним как есть, они нужны для запросов
            safe = replace(alert, annotations={k: redact(v).text for k, v in alert.annotations.items()})
            key = group_key(alert, self.group_by) if self.group_wait > timedelta(0) else None
            leader = None
            if key and self.group_join > timedelta(0):
                leader = self.store.open_incident(key, now - self.group_join)
            self.store.enqueue(safe, now, key, leader)
            self._wake.set()
            if leader is not None:
                log.info("шаг 1/7 алерт %s принят и присоединён к расследованию №%s: та же поломка", alert.name, leader)
                return "joined"
            wait = f", жду соседние алерты {self.group_wait.total_seconds():.0f} с" if key else ""
            log.info("шаг 1/7 алерт %s принят, метки %s%s", alert.name, dict(alert.labels), wait)
        else:
            reason = "он уже погас" if decision == "resolved" else "такой же недавно разбирали"
            log.info("алерт %s пропущен: %s", alert.name, reason)
            if decision == "resolved":
                self.settle(alert.fingerprint)
        return decision

    def settle(self, fingerprint: str) -> None:
        """Алерт погас сам. Если его расследование никто не взял, напоминать о нём больше незачем."""
        if self.store.settle(fingerprint, self._clock()):
            log.info("алерт %s погас, напоминаний о нём не будет", fingerprint)

    def _system_context(self, alert: Alert) -> str:
        """Описание namespace алерта из последней карты системы. Пусто, если осмотра ещё не было."""
        system_map = links.current_map(self.store)
        # у алерта вне Kubernetes метки namespace нет: ему подходит группа сервисов без namespace, если она есть
        return system_map.describe(system_map.home(alert.labels, alert.subject_values())) if system_map else ""

    def _neighbourhood(self, alert: Alert) -> tuple[list[str], list[str]]:
        """От кого зависит сервис, о котором алерт, и какие job мониторинга к нему точно не относятся.

        Второе нужно, когда в системе несколько сервисов с одним именем: в двух проектах Docker есть свой db.
        Без этого сборщик метрик чужой базы приписывался бы к алерту по одному совпадению имени.
        Оба списка пусты, если карты нет или сервиса на ней нет.
        """
        system_map = links.current_map(self.store)
        if system_map is None:
            return [], []
        home = system_map.home(alert.labels, alert.subject_values())
        job = alert.labels.get("job")
        needs: list[str] = []
        mine = [
            c
            for c in system_map.components
            if c.namespace == home and (c.name in alert.subject_values() or (job and job in c.metrics_jobs))
        ]
        if not mine:
            return [], []
        for c in mine:
            needs += [d for d in c.depends_on if d not in needs and ":" not in d]
        here = {j for c in system_map.components if c.namespace == home for j in c.metrics_jobs}
        elsewhere = {j for c in system_map.components if c.namespace != home for j in c.metrics_jobs}
        return needs[:6], sorted(elsewhere - here)

    def _changes(self, alert: Alert, start: datetime, end: datetime) -> list[Evidence]:
        """Что менялось у сервиса и его соседей перед алертом. Пусто, если карты нет или ничего не менялось."""
        rows = self.store.changes(changes.lookback(start), end)
        found = changes.evidence_for(links.current_map(self.store), rows, alert) if rows else None
        return [found] if found else []

    def _history(self, alert: Alert, investigation_id: int) -> list[str]:
        """Что было по такому же алерту раньше. Берётся из базы, модель в этом не участвует."""
        since = self._clock() - timedelta(days=HISTORY_DAYS)
        total, rows = self.store.history(alert.fingerprint, investigation_id, since, HISTORY_SHOWN)
        cases = [
            PastCase(r["id"], datetime.fromisoformat(r["created_at"]), r["result"] or "", r["cause"], r["verdict"])
            for r in rows
        ]
        return history_lines(total, cases, HISTORY_DAYS)

    def _idle_timeout(self) -> float:
        """Сколько спать до следующей проверки очереди: до момента, когда дождётся соседей самый старый алерт."""
        oldest = self.store.next_due()
        if oldest is None:
            return IDLE_POLL_S
        wait = (oldest + self.group_wait - self._clock()).total_seconds()
        return min(IDLE_POLL_S, max(0.05, wait))

    async def _notify(self, notifier: Notifier, title: str, text: str) -> None:
        try:
            await notifier.send(title, text)
        except Exception as exc:  # один канал не должен мешать остальным
            NOTIFY_ERRORS.labels(notifier.name).inc()
            log.error("канал %s не доставил отчёт: %s", notifier.name, exc)

    async def _page(self, notifier: Notifier, investigation_id: int, title: str, text: str) -> bool:
        """Доставляет отчёт. Канал, где можно ответить «взял», получает его с кнопкой: тогда возвращается правда."""
        if not isinstance(notifier, Pager):
            await self._notify(notifier, title, text)
            return False
        try:
            await notifier.page(investigation_id, title, text)
        except Exception as exc:
            NOTIFY_ERRORS.labels(notifier.name).inc()
            log.error("канал %s не доставил отчёт: %s", notifier.name, exc)
            return False
        return True

    async def _announce_late(self, late_id: int, alert: Alert, leader_id: int) -> None:
        """Опоздавший алерт: вместо второго разбора короткое сообщение со ссылкой на первый."""
        leader = self.store.get(leader_id)
        if leader is None:
            return
        raw = leader["alert"]
        main = Alert(
            raw["name"],
            raw["status"],
            raw["labels"],
            raw["annotations"],
            datetime.fromisoformat(raw["starts_at"]),
            raw["fingerprint"],
        )
        key = group_key(alert, self.group_by) or ""
        text = late_note(alert, leader_id, main, key, finished=leader["status"] == "done")
        MERGED.inc()
        await asyncio.gather(*(self._notify(n, alert.name, text) for n in self.notifiers))

    async def run_once(self) -> bool:
        """Обрабатывает одно расследование. False, если очередь пуста."""
        late = self.store.claim_late(self._clock())
        if late is not None:
            await self._announce_late(*late)
            return True
        claimed = self.store.claim(self._clock(), self.group_wait)
        if claimed is None:
            return False
        investigation_id, alert, related = claimed
        MERGED.inc(len(related))
        names = ", вместе с ним: " + ", ".join(a.name for a in related) if related else ", соседних алертов не пришло"
        log.info("шаг 2/7 расследование №%s начато: %s%s", investigation_id, alert.name, names)
        needs, foreign_jobs = self._neighbourhood(alert)
        try:
            outcome = await investigate(
                alert,
                collectors=self.collectors,
                reasoner=self.reasoner,
                playbooks=self.playbooks,
                before=self.before,
                after=self.after,
                system_context=self._system_context(alert),
                related=related,
                history=self._history(alert, investigation_id),
                extra=lambda start, end: self._changes(alert, start, end),
                needs=needs,
                foreign_jobs=foreign_jobs,
            )
            outcome.report += f"\nРасследование №{investigation_id}"
            self.store.complete(investigation_id, outcome, self._clock())
            found = links.learn(self.store, alert, outcome.evidence, self._clock())
            if found:
                log.info("        в логах замечено связей с другими сервисами: %s", found)
        except Exception as exc:  # ошибка в нашем коде: помечаем и идём дальше, очередь не должна встать
            CRASHES.inc()
            log.exception("расследование №%s (%s) упало", investigation_id, alert.name)
            self.store.fail(investigation_id, f"{type(exc).__name__}: {exc}", self._clock())
            return True
        paged = await asyncio.gather(
            *(self._page(n, investigation_id, alert.name, outcome.report) for n in self.notifiers)
        )
        if any(paged):
            # с этого момента идёт отсчёт: не взял никто, напомним
            self.store.mark_paged(investigation_id, self._clock())
        log.info("шаг 7/7 расследование №%s закончено, итог: %s", investigation_id, outcome.result)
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
                await asyncio.wait_for(self._wake.wait(), timeout=self._idle_timeout())
            except TimeoutError:
                continue

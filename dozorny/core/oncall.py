"""Дежурство: кто взял расследование и что делать, пока его никто не взял.

Отчёт уходит в канал с кнопкой «Взял». Нажал, и всем видно, что этим занимаются. Не нажал никто,
dozorny напоминает, а после второго напоминания зовёт старших. Напоминаний конечное число: дальше это шум.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from ..ports import Pager, Store
from .models import Waiting

log = logging.getLogger("dozorny.oncall")

NAME_LIMIT = 60
REMIND_TICK_S = 30
NO_PAGER_S = 5  # канала с кнопкой нет: ждём, не появится ли он на странице интеграций
FAILED_S = 30  # канал не отвечает: не стучимся в него без остановки
CAUSE_SHOWN = 90


@dataclass(frozen=True)
class Policy:
    remind_after: timedelta = timedelta(minutes=10)  # столько ждём до первого напоминания и между следующими
    max_reminders: int = 3  # ноль: не напоминать вовсе

    @property
    def on(self) -> bool:
        return self.max_reminders > 0 and self.remind_after > timedelta(0)


def clean_name(who: str) -> str:
    """Имя приходит из чата или из формы: оставляем одну короткую строку без управляющих символов."""
    return " ".join("".join(ch for ch in who if ch.isprintable()).split())[:NAME_LIMIT]


def take(store: Store, investigation_id: int, who: str, via: str, now: datetime) -> dict[str, Any] | None:
    """Отмечает, что человек взял расследование. None, если такого расследования нет или имя пустое."""
    who = clean_name(who)
    if not who:
        return None
    taken = store.acknowledge(investigation_id, who, via, now)
    if taken and taken["fresh"]:
        log.info("расследование №%s взял %s (%s)", investigation_id, who, via)
    return taken


async def take_here(
    store: Store, pagers: Sequence[Pager], investigation_id: int, who: str, via: str, now: datetime
) -> dict[str, Any] | None:
    """Расследование взяли не в чате, а в интерфейсе или через API. Чат об этом узнаёт отдельным сообщением."""
    taken = take(store, investigation_id, who, via, now)
    if taken and taken["fresh"]:
        for pager in pagers:
            try:
                await pager.taken(investigation_id, taken["alert_name"], taken["by"])
            except Exception as exc:  # взятым оно уже отмечено, не получилось только рассказать об этом в чате
                log.warning("канал %s не узнал, что расследование №%s взяли: %s", pager.name, investigation_id, exc)
    return taken


def pagers_of(notifiers: Sequence[Any]) -> list[Pager]:
    """Каналы, в которых есть кнопка «Взял»."""
    return [n for n in notifiers if isinstance(n, Pager)]


def due(rows: Sequence[dict[str, Any]], now: datetime, policy: Policy) -> list[tuple[Waiting, int]]:
    """О каких невзятых расследованиях пора напомнить. Рядом с каждым, сколько раз о нём уже напоминали."""
    if not policy.on:
        return []
    found = []
    for row in rows:
        waited = now - datetime.fromisoformat(row["paged_at"])
        if row["reminders"] < policy.max_reminders and waited >= policy.remind_after * (row["reminders"] + 1):
            cause = " ".join(str(row.get("cause") or "").split())
            if len(cause) > CAUSE_SHOWN:
                cause = cause[: CAUSE_SHOWN - 1].rstrip() + "…"
            title = f"{row['alert_name']}: {cause}" if cause else str(row["alert_name"])
            found.append((Waiting(int(row["id"]), title, int(waited.total_seconds() // 60)), int(row["reminders"])))
    return found


async def remind_once(store: Store, pagers: Sequence[Pager], policy: Policy, now: datetime) -> int:
    """Напоминает обо всех, о ком пора, одним сообщением. Возвращает, о скольких расследованиях напомнил."""
    waiting = due(store.untaken(), now, policy)
    if not waiting or not pagers:
        return 0
    # Первое напоминание идёт тем же дежурным. Со второго зовём старших, если для них задан отдельный чат.
    escalate = any(reminders >= 1 for _, reminders in waiting)
    items = [w for w, _ in waiting]
    delivered = False
    for pager in pagers:
        try:
            await pager.remind(items, escalate)
            delivered = True
        except Exception as exc:
            log.error("канал %s не доставил напоминание: %s", pager.name, exc)
    if delivered:
        # не дошло ни в один канал: счётчик не трогаем, попробуем на следующем круге
        store.note_reminders([w.investigation_id for w in items], now)
        log.info("напомнил о невзятых расследованиях: %s", ", ".join(f"№{w.investigation_id}" for w in items))
    return len(items) if delivered else 0


async def hear_once(store: Store, pager: Pager, clock: Callable[[], datetime]) -> int:
    """Забирает у канала нажатия «Взял» и отвечает на каждое. Возвращает, сколько расследований взято."""
    fresh = 0
    for press in await pager.presses():
        taken = take(store, press.investigation_id, press.who, pager.name, clock())
        try:
            if taken is None:
                await pager.answer(press, "Такого расследования уже нет.")
            elif taken["fresh"]:
                fresh += 1
                number = f"№{press.investigation_id}"
                await pager.answer(
                    press,
                    f"Записал: расследование {number} за тобой.",
                    by=taken["by"],
                    announce=f"Расследование {number} ({taken['alert_name']}) взял {taken['by']}.",
                )
            else:
                await pager.answer(press, f"Уже взял {taken['by']}.", by=taken["by"])
        except Exception as exc:  # расследование уже отмечено взятым, не получилось только сказать об этом
            log.warning("канал %s не принял ответ на нажатие: %s", pager.name, exc)
    return fresh


async def listen_forever(store: Store, pagers: Callable[[], Sequence[Pager]], clock: Callable[[], datetime]) -> None:
    """Слушает нажатия во всех каналах с кнопкой. Список каналов читается заново каждый круг: его меняют на ходу."""
    failing: set[str] = set()
    while True:
        current = list(pagers())
        if not current:
            await asyncio.sleep(NO_PAGER_S)
            continue
        results = await asyncio.gather(*(hear_once(store, p, clock) for p in current), return_exceptions=True)
        broken = False
        for pager, result in zip(current, results, strict=True):
            if isinstance(result, asyncio.CancelledError):
                raise result
            if isinstance(result, BaseException):
                broken = True
                if pager.name not in failing:  # об одной и той же беде пишем один раз
                    log.warning("канал %s не отдаёт нажатия «Взял»: %s", pager.name, result)
                failing.add(pager.name)
            elif pager.name in failing:
                failing.discard(pager.name)
                log.info("канал %s снова отдаёт нажатия", pager.name)
        if broken:
            await asyncio.sleep(FAILED_S)


async def remind_forever(
    store: Store,
    pagers: Callable[[], Sequence[Pager]],
    policy: Callable[[], Policy],
    clock: Callable[[], datetime],
) -> None:
    while True:
        try:
            await remind_once(store, list(pagers()), policy(), clock())
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("напоминание о невзятых расследованиях не удалось")
        await asyncio.sleep(REMIND_TICK_S)

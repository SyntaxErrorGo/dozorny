"""Опрос источников алертов: dozorny сам спрашивает у мониторинга, что горит."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime

from ..ports import AlertFeed
from .worker import Worker

log = logging.getLogger("dozorny.poller")


async def poll_once(feed: AlertFeed, worker: Worker, offered: set[tuple[str, datetime]] | None = None) -> int:
    """Берёт у источника горящие алерты и отдаёт в работу те, что ещё не разбирались. Возвращает, сколько взято.

    offered: что уже предлагали в прошлые опросы. Алерт, который не взяли из-за недавнего такого же,
    второй раз за то же срабатывание не предлагается: иначе журнал забивается одной и той же строкой.
    """
    taken = 0
    firing = await feed.firing()
    for alert in firing:
        key = (alert.fingerprint, alert.starts_at)
        if offered is not None:
            if key in offered:
                continue
            offered.add(key)  # запоминаем всё, что горит: по этому же списку видно, что алерт погас
        # Алерт горит долго, а опрос идёт часто. Берём его один раз: пока по нему нет расследования,
        # начатого после того, как он загорелся. Правило переживает перезапуск, память для него не нужна.
        seen = worker.store.last_seen(alert.fingerprint)
        if seen is not None and seen >= alert.starts_at:
            continue
        if worker.submit(alert) in ("accepted", "joined"):
            taken += 1
    if offered is not None:
        still = {(a.fingerprint, a.starts_at) for a in firing}
        # Источник, который опрашивают, не присылает «погас», как вебхук. Погасшим считаем алерт,
        # которого больше нет в ответе: о нём перестают напоминать и забывают.
        for fingerprint in {f for f, _ in offered - still} - {f for f, _ in still}:
            worker.settle(fingerprint)
        offered &= still
    return taken


async def poll_forever(feed: AlertFeed, worker: Worker, interval_s: float) -> None:
    failing = False
    offered: set[tuple[str, datetime]] = set()
    while True:
        try:
            await poll_once(feed, worker, offered)
            if failing:
                log.info("источник алертов %s снова отвечает", feed.name)
            failing = False
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # об одной и той же беде пишем один раз, а не каждые полминуты
            if not failing:
                log.warning("источник алертов %s не отвечает: %s: %s", feed.name, type(exc).__name__, exc)
            failing = True
        await asyncio.sleep(interval_s)

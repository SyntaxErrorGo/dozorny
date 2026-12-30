"""HTTP-маршруты. Логики здесь нет: принять запрос, отдать ядру, ответить."""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import logging
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from prometheus_client import CONTENT_TYPE_LATEST, Counter, generate_latest
from pydantic import BaseModel, Field

from ..core import links, oncall
from ..core.poller import poll_forever
from ..wiring import Deps
from .ui import mount_ui

log = logging.getLogger("dozorny")

WEBHOOKS = Counter("dozorny_webhook_alerts_total", "Алерты из вебхука", ["intake", "decision"])
DENIED = Counter("dozorny_auth_denied_total", "Запросы без верного секрета")


class AckIn(BaseModel):
    who: str = Field(min_length=1, max_length=100)


class FeedbackIn(BaseModel):
    verdict: Literal["correct", "partial", "wrong"]
    comment: str = Field(default="", max_length=2000)
    author: str = Field(default="", max_length=100)


MAP_REFRESH_S = 120


def create_app(deps: Deps) -> FastAPI:
    worker = deps.worker

    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        task = asyncio.create_task(worker.run_forever())
        start_background()
        try:
            yield
        finally:
            await stop_background()
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    app = FastAPI(title="dozorny", lifespan=lifespan)

    # Осмотр системы и опрос алертов зависят от источников. Когда источники меняют на экране подключения,
    # эти задачи перезапускаются, а разбор очереди идёт как шёл.
    background: list[asyncio.Task[None]] = []

    def start_background() -> None:
        background.append(asyncio.create_task(_survey()))  # осмотр при старте не задерживает приём алертов
        background.extend(asyncio.create_task(poll_forever(feed, worker, every)) for feed, every in deps.feeds)
        # Дежурство: слушаем кнопку «Взял» и напоминаем о невзятом. Каналы и сроки читаются на каждом круге,
        # потому что их меняют на странице интеграций, не перезапуская сервис.
        background.append(asyncio.create_task(oncall.listen_forever(worker.store, pagers, _now)))
        background.append(asyncio.create_task(oncall.remind_forever(worker.store, pagers, lambda: deps.oncall, _now)))

    def pagers() -> list[Any]:
        return oncall.pagers_of(worker.notifiers)

    def _now() -> datetime:
        return datetime.now(UTC)

    async def stop_background() -> None:
        for job in background:
            job.cancel()
        for job in background:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await job
        background.clear()

    async def reload() -> None:
        await stop_background()
        start_background()

    deps.reload = reload

    async def _survey() -> None:
        while True:
            try:
                await deps.refresh_map()
            except Exception:
                log.exception("осмотр системы не удался")
            if not deps.auto_map:
                return  # карта по списку namespace строится один раз, обновляет её команда discover
            await asyncio.sleep(MAP_REFRESH_S)  # сервисы и правила у мониторинга меняются, карта не должна устареть

    def auth(request: Request) -> None:
        if not deps.token:
            return
        header = request.headers.get("authorization", "")
        given = header[7:] if header.lower().startswith("bearer ") else request.headers.get("x-dozorny-token", "")
        if not hmac.compare_digest(given.encode(), deps.token.encode()):
            DENIED.inc()
            raise HTTPException(401, "нужен секрет: заголовок Authorization: Bearer или X-Dozorny-Token")

    @app.post("/webhook/{intake}", status_code=202, dependencies=[Depends(auth)])
    async def webhook(intake: str, request: Request) -> dict[str, int]:
        adapter = deps.intakes.get(intake)
        if adapter is None:
            raise HTTPException(404, f"неизвестный вход: {intake}")
        payload: Any = await request.json()
        if not isinstance(payload, dict):
            raise HTTPException(400, "ожидается JSON-объект")
        accepted = 0
        for alert in adapter.parse(payload):
            decision = worker.submit(alert)  # алерт уже в базе, отвечаем сразу и модель не ждём
            WEBHOOKS.labels(intake, decision).inc()
            accepted += decision == "accepted"
        return {"accepted": accepted}

    @app.get("/api/investigations", dependencies=[Depends(auth)])
    async def investigations(limit: int = 50) -> list[dict[str, Any]]:
        return worker.store.recent(max(1, min(limit, 500)))

    @app.get("/api/investigations/{investigation_id}", dependencies=[Depends(auth)])
    async def investigation(investigation_id: int) -> dict[str, Any]:
        item = worker.store.get(investigation_id)
        if item is None:
            raise HTTPException(404, "такого расследования нет")
        return item

    @app.post("/api/investigations/{investigation_id}/feedback", status_code=201, dependencies=[Depends(auth)])
    async def feedback(investigation_id: int, body: FeedbackIn) -> dict[str, str]:
        if not worker.store.add_feedback(investigation_id, body.verdict, body.comment, body.author, datetime.now(UTC)):
            raise HTTPException(404, "такого расследования нет")
        return {"status": "saved"}

    @app.post("/api/investigations/{investigation_id}/ack", dependencies=[Depends(auth)])
    async def ack(investigation_id: int, body: AckIn) -> dict[str, Any]:
        """Отметить, что расследование взято. Первый остаётся первым: повторный вызов вернёт того, кто успел раньше."""
        taken = await oncall.take_here(worker.store, pagers(), investigation_id, body.who, "api", _now())
        if taken is None:
            raise HTTPException(404, "такого расследования нет или имя пустое")
        return {"by": taken["by"], "at": taken["at"], "via": taken["via"], "fresh": taken["fresh"]}

    @app.get("/api/map", dependencies=[Depends(auth)])
    async def system_map() -> dict[str, Any]:
        found = links.current_map(worker.store)
        if found is None:
            raise HTTPException(404, "карты системы ещё нет: осмотр не настроен или не выполнялся")
        return found.to_json()

    @app.get("/healthz")
    async def healthz() -> dict[str, Any]:
        return {
            "status": "ok",
            "intakes": sorted(deps.intakes),
            "sources": [c.name for c in worker.collectors],
            "notifiers": [n.name for n in worker.notifiers],
            "playbooks": [p.name for p in worker.playbooks],
            "model": worker.reasoner.model,
            "auth": bool(deps.token),
        }

    @app.get("/metrics")
    async def metrics() -> Response:
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    mount_ui(app, deps)
    return app

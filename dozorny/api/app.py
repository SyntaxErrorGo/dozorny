"""HTTP-маршруты. Логики здесь нет: принять запрос, отдать ядру, ответить."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import FastAPI, HTTPException, Request, Response
from prometheus_client import CONTENT_TYPE_LATEST, Counter, generate_latest

from ..core.models import Alert
from ..core.pipeline import investigate
from ..core.policy import Cooldown
from ..wiring import Deps

log = logging.getLogger("dozorny")

WEBHOOKS = Counter("dozorny_webhook_alerts_total", "Алерты из вебхука", ["intake", "decision"])


def create_app(deps: Deps) -> FastAPI:
    app = FastAPI(title="dozorny")
    cooldown = Cooldown(deps.cooldown_min)
    queue = asyncio.Semaphore(1)  # модель на CPU тянет один разбор за раз
    tasks: set[asyncio.Task[None]] = set()

    async def run(alert: Alert) -> None:
        async with queue:
            try:
                await investigate(
                    alert,
                    collectors=deps.collectors,
                    reasoner=deps.reasoner,
                    notifiers=deps.notifiers,
                    before=deps.before,
                    after=deps.after,
                )
            except Exception:
                log.exception("расследование %s упало", alert.name)

    @app.post("/webhook/{intake}", status_code=202)
    async def webhook(intake: str, request: Request) -> dict[str, int]:
        adapter = deps.intakes.get(intake)
        if adapter is None:
            raise HTTPException(404, f"неизвестный вход: {intake}")
        payload: Any = await request.json()
        if not isinstance(payload, dict):
            raise HTTPException(400, "ожидается JSON-объект")
        accepted = 0
        for alert in adapter.parse(payload):
            decision = cooldown.decide(alert)
            WEBHOOKS.labels(intake, decision).inc()
            if decision != "accepted":
                continue
            task = asyncio.create_task(run(alert))  # отвечаем сразу, отправитель не ждёт модель
            tasks.add(task)
            task.add_done_callback(tasks.discard)
            accepted += 1
        return {"accepted": accepted}

    @app.get("/healthz")
    async def healthz() -> dict[str, Any]:
        return {
            "status": "ok",
            "intakes": sorted(deps.intakes),
            "sources": [c.name for c in deps.collectors],
            "notifiers": [n.name for n in deps.notifiers],
            "model": deps.reasoner.model,
        }

    @app.get("/metrics")
    async def metrics() -> Response:
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    return app

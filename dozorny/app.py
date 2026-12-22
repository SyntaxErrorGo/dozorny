from __future__ import annotations

import asyncio
import logging
import time

from fastapi import FastAPI, Request, Response
from prometheus_client import CONTENT_TYPE_LATEST, Counter, generate_latest

from . import config, sources
from .llm import LLM
from .models import Alert
from .pipeline import investigate

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("dozorny")

WEBHOOKS = Counter("dozorny_webhook_alerts_total", "Алерты из вебхука", ["decision"])


def create_app(cfg: dict | None = None, srcs=None, llm=None) -> FastAPI:
    cfg = cfg or config.load()
    srcs = srcs if srcs is not None else sources.build(cfg["sources"])
    llm = llm or LLM(cfg["llm"])
    app = FastAPI(title="dozorny")
    seen: dict[str, float] = {}
    queue = asyncio.Semaphore(1)  # модель на CPU тянет один разбор за раз
    tasks: set[asyncio.Task] = set()

    async def run(alert: Alert) -> None:
        async with queue:
            try:
                await investigate(alert, srcs, llm, cfg)
            except Exception:
                log.exception("расследование %s упало", alert.name)

    @app.post("/webhook/alertmanager", status_code=202)
    async def alertmanager(request: Request):
        payload = await request.json()
        accepted = 0
        for raw in payload.get("alerts", []):
            alert = Alert.from_alertmanager(raw)
            if alert.status != "firing":
                WEBHOOKS.labels("resolved").inc()
                continue
            now = time.monotonic()
            if now - seen.get(alert.fingerprint, -1e9) < cfg["cooldown_min"] * 60:
                WEBHOOKS.labels("cooldown").inc()
                continue
            seen[alert.fingerprint] = now
            WEBHOOKS.labels("accepted").inc()
            task = asyncio.create_task(run(alert))  # отвечаем сразу, Alertmanager не ждёт модель
            tasks.add(task)
            task.add_done_callback(tasks.discard)
            accepted += 1
        return {"accepted": accepted}

    @app.get("/healthz")
    async def healthz():
        return {"status": "ok", "sources": [s.name for s in srcs], "model": llm.model}

    @app.get("/metrics")
    async def metrics():
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    app.state.tasks = tasks
    return app

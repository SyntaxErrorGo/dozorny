"""Учебный сервис заказов: каждый запрос пишет строку в Postgres. Его мы и будем ломать."""
import json
import logging
import os
import random
import time
from datetime import datetime, timezone

import psycopg
from fastapi import FastAPI, Response
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest

DSN = os.environ["DATABASE_URL"]
LOG_FILE = os.environ.get("LOG_FILE", "/logs/shop.log")


class JsonLine(logging.Formatter):
    def format(self, record):
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "+0000"
        return json.dumps({"ts": ts, "level": record.levelname.lower(), "service": "shop", "msg": record.getMessage()}, ensure_ascii=False)


log = logging.getLogger("shop")
log.setLevel(logging.INFO)
for handler in (logging.StreamHandler(), logging.FileHandler(LOG_FILE)):
    handler.setFormatter(JsonLine())
    log.addHandler(handler)

REQUESTS = Counter("http_requests_total", "Запросы", ["path", "status"])
LATENCY = Histogram("http_request_duration_seconds", "Время ответа", ["path"], buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1, 2, 5))

app = FastAPI()


@app.post("/order")
def order(response: Response):
    started = time.monotonic()
    order_id = random.randint(100000, 999999)
    status = 200
    try:
        with psycopg.connect(DSN, connect_timeout=2, options="-c statement_timeout=2000") as conn:
            conn.execute("INSERT INTO orders (id, amount) VALUES (%s, %s)", (order_id, random.randint(100, 9000)))
        log.info("order %s created in %d ms", order_id, (time.monotonic() - started) * 1000)
    except Exception as exc:
        status = 503
        log.error("order %s failed: %s: %s", order_id, type(exc).__name__, str(exc).strip().replace("\n", " "))
    REQUESTS.labels("/order", str(status)).inc()
    LATENCY.labels("/order").observe(time.monotonic() - started)
    response.status_code = status
    return {"id": order_id, "ok": status == 200}


@app.get("/metrics")
def metrics():
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

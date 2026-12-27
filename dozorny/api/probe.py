"""Проверка адресов на экране подключения: отвечает ли система и что в ней нашлось."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx

TIMEOUT_S = 6
TRANSPORT: httpx.AsyncBaseTransport | None = None  # подменяется в тестах


@dataclass(frozen=True)
class Probe:
    name: str
    ok: bool
    text: str


async def _get(url: str) -> Any:
    async with httpx.AsyncClient(timeout=TIMEOUT_S, transport=TRANSPORT) as client:
        r = await client.get(url)
        r.raise_for_status()
        return r.json()


def _failed(name: str, exc: Exception) -> Probe:
    reason = str(exc).splitlines()[0] if str(exc) else type(exc).__name__
    return Probe(name, False, f"не отвечает: {reason[:200]}")


async def prometheus(url: str) -> Probe:
    try:
        targets = await _get(f"{url}/api/v1/targets?state=active")
        rules = await _get(f"{url}/api/v1/rules?type=alert")
        jobs = {(t.get("labels") or {}).get("job") for t in targets["data"]["activeTargets"]} - {None}
        alerts = sum(len(g.get("rules") or []) for g in rules["data"]["groups"])
    except Exception as exc:
        return _failed("Prometheus", exc)
    if not jobs:
        return Probe("Prometheus", True, "отвечает, но никого не опрашивает: карта сервисов будет пустой")
    return Probe("Prometheus", True, f"сервисов найдено: {len(jobs)}, правил алертов: {alerts}")


async def loki(url: str) -> Probe:
    try:
        labels = (await _get(f"{url}/loki/api/v1/labels")).get("data") or []
    except Exception as exc:
        return _failed("Loki", exc)
    if not labels:
        return Probe("Loki", True, "отвечает, но логов в нём пока нет")
    return Probe("Loki", True, f"отвечает, метки потоков: {', '.join(map(str, labels[:8]))}")


async def opensearch(url: str) -> Probe:
    try:
        rows = await _get(f"{url}/_cat/indices?format=json&h=index")
        indices = [r["index"] for r in rows if not str(r["index"]).startswith(".")]
    except Exception as exc:
        return _failed("OpenSearch", exc)
    if not indices:
        return Probe("OpenSearch", True, "отвечает, но индексов с логами в нём нет")
    return Probe("OpenSearch", True, f"отвечает, индексов: {len(indices)}")


async def docker(url: str) -> Probe:
    try:
        boxes = await _get(f"{url}/containers/json?all=1")
        running = sum(1 for b in boxes if b.get("State") == "running")
    except Exception as exc:
        return _failed("Docker", exc)
    return Probe("Docker", True, f"контейнеров: {len(boxes)}, из них работает {running}")


async def model(base_url: str, name: str) -> Probe:
    try:
        known = [str(m.get("id")) for m in (await _get(f"{base_url}/models")).get("data") or []]
    except Exception as exc:
        return _failed("Модель", exc)
    if name not in known:
        have = ", ".join(known[:6]) or "ни одной"
        return Probe("Модель", False, f"сервер отвечает, но модели {name} на нём нет. Есть: {have}")
    return Probe("Модель", True, f"{name} на месте")

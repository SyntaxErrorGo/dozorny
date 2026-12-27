"""Алерты, которые dozorny забирает у Prometheus сам, без вебхука.

Так для подключения хватает одного адреса: в настройках Alertmanager ничего менять не надо.
Оборотная сторона: Prometheus не знает про заглушки и подавления Alertmanager, заглушённый алерт тоже будет разобран.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import Any

import httpx

from ...core.models import Alert


class PrometheusAlerts:
    name = "prometheus"

    def __init__(self, url: str, timeout_s: float = 10, transport: httpx.AsyncBaseTransport | None = None):
        self.url = url.rstrip("/")
        self.timeout_s = timeout_s
        self._transport = transport  # подменяется в тестах

    async def firing(self) -> list[Alert]:
        async with httpx.AsyncClient(timeout=self.timeout_s, transport=self._transport) as client:
            r = await client.get(f"{self.url}/api/v1/alerts")
            r.raise_for_status()
        return [self._one(raw) for raw in r.json()["data"]["alerts"] if raw.get("state") == "firing"]

    @staticmethod
    def _one(raw: dict[str, Any]) -> Alert:
        labels = {str(k): str(v) for k, v in (raw.get("labels") or {}).items()}
        try:
            starts_at = datetime.fromisoformat(str(raw.get("activeAt", "")).replace("Z", "+00:00"))
        except ValueError:
            starts_at = datetime.now(UTC)
        if starts_at.tzinfo is None:
            starts_at = starts_at.replace(tzinfo=UTC)
        # У Prometheus нет готового отпечатка алерта. Считаем его из меток: тот же алерт на том же объекте
        # получит тот же отпечаток и после перезапуска.
        key = "|".join(f"{k}={v}" for k, v in sorted(labels.items()))
        return Alert(
            name=labels.get("alertname", "unknown"),
            status="firing",
            labels=labels,
            annotations={str(k): str(v) for k, v in (raw.get("annotations") or {}).items()},
            starts_at=starts_at,
            fingerprint="prom:" + hashlib.sha256(key.encode()).hexdigest()[:16],
        )

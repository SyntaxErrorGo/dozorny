"""Логи из Grafana Loki."""

from __future__ import annotations

import json
import os
import time
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

from ...core.links import FAILURES, extract
from ...core.models import Alert, Evidence
from ...core.sysmap import LOGS_ONLY, NO_NAMESPACE, Component, SystemMap
from ...reduce import logs

AUTO = "auto"
# Метки потоков, под которыми в Loki обычно записано имя сервиса. Порядок от точного к общему.
STREAM_LABELS = ("pod", "container", "service_name", "service", "app", "job", "compose_service", "host", "instance")
LABELS_TTL_S = 300  # набор потоков меняется редко, а спрашивать его на каждый алерт незачем


class LokiConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["loki"]
    url: str
    # Отбор потоков на LogQL с метками алерта, например '{namespace="$namespace", pod="$pod"}'.
    # auto: dozorny сам находит поток, в метках которого стоит имя сервиса из алерта.
    query: str = AUTO
    # Если строка лога записана в JSON, текст берётся из первого непустого поля этого списка.
    message_field: str | list[str] = ["message", "msg", "log"]
    level_field: str = "level"
    title: str = "Логи за окно, свёрнутые в шаблоны (время в UTC)"
    limit: int = Field(default=2000, gt=0, le=5000)
    top: int = Field(default=15, gt=0)
    timeout_s: float = Field(default=20, gt=0)
    tenant: str | None = None  # заголовок X-Scope-OrgID, нужен в Loki с несколькими арендаторами
    token_env: str = "LOKI_TOKEN"
    user: str | None = None
    password_env: str = "LOKI_PASSWORD"


def _ns(at: datetime) -> int:
    return int(at.timestamp()) * 10**9


class LokiCollector:
    name = "loki"
    config_model = LokiConfig

    def __init__(self, cfg: LokiConfig, transport: httpx.AsyncBaseTransport | None = None):
        self.cfg = cfg
        self.url = cfg.url.rstrip("/")
        self.auth = (cfg.user, os.environ.get(cfg.password_env, "")) if cfg.user else None
        self.headers = {"X-Scope-OrgID": cfg.tenant} if cfg.tenant else {}
        token = os.environ.get(cfg.token_env, "")
        if token:
            self.headers["Authorization"] = f"Bearer {token}"
        self.message_fields = [cfg.message_field] if isinstance(cfg.message_field, str) else cfg.message_field
        self._transport = transport  # подменяется в тестах
        self._values: dict[str, tuple[float, set[str]]] = {}

    async def _label_values(self, client: httpx.AsyncClient, label: str, start: datetime, end: datetime) -> set[str]:
        cached = self._values.get(label)
        if cached and cached[0] > time.monotonic():
            return cached[1]
        r = await client.get(
            f"{self.url}/loki/api/v1/label/{label}/values", params={"start": _ns(start), "end": _ns(end)}
        )
        r.raise_for_status()
        values = {str(v) for v in r.json().get("data") or []}
        self._values[label] = (time.monotonic() + LABELS_TTL_S, values)
        return values

    async def _find_stream(
        self, client: httpx.AsyncClient, alert: Alert, start: datetime, end: datetime
    ) -> tuple[str | None, str]:
        """Ищет поток логов сервиса, о котором алерт. Возвращает отбор и объяснение, если не нашёл."""
        subjects = alert.subject_values()
        if not subjects:
            return None, "у алерта нет меток с именем сервиса, пода или хоста"
        for label in STREAM_LABELS:
            values = await self._label_values(client, label, start, end)
            for subject in subjects:
                if subject in values:
                    return f'{{{label}="{subject}"}}', ""
                # под деплоймента называется его именем с хвостом: shop-7d9f8-x2k
                if label == "pod" and any(v.startswith(subject + "-") for v in values):
                    return f'{{pod=~"{subject}-.+"}}', ""
        return None, f"в метках потоков {', '.join(STREAM_LABELS)} нет ни одного из значений: {', '.join(subjects)}"

    def _split(self, line: str, stream: dict[str, Any]) -> tuple[str, str]:
        """Уровень и текст одной строки. Строка может быть обычным текстом или записью в JSON."""
        level = str(stream.get(self.cfg.level_field) or stream.get("detected_level") or "")
        if line.lstrip().startswith("{"):
            try:
                record = json.loads(line)
            except ValueError:
                return level, line
            if isinstance(record, dict):
                level = str(record.get(self.cfg.level_field) or level)
                for name in self.message_fields:
                    if record.get(name) not in (None, ""):
                        return level, str(record[name])
        return level, line

    async def collect(self, alert: Alert, start: datetime, end: datetime) -> list[Evidence]:
        cfg = self.cfg
        async with httpx.AsyncClient(
            timeout=cfg.timeout_s, auth=self.auth, headers=self.headers, transport=self._transport
        ) as client:
            if cfg.query == AUTO:
                selector, why = await self._find_stream(client, alert, start, end)
                if selector is None:
                    text = f"Логи этого сервиса в Loki не найдены: {why}."
                    return [Evidence(self.name, cfg.title, text, {"lines": 0, "templates": 0})]
            else:
                # Отбор про под не подходит алерту про сервис и наоборот: такой источник молча пропускается.
                if alert.missing_labels(cfg.query):
                    return []
                selector = alert.render(cfg.query)
            r = await client.get(
                f"{self.url}/loki/api/v1/query_range",
                params={
                    "query": selector,
                    "start": _ns(start),
                    "end": _ns(end),
                    "limit": cfg.limit,
                    "direction": "backward",
                },
            )
            r.raise_for_status()
            total = await self._total(client, selector, start, end)

        rows: list[tuple[datetime, str, str]] = []
        for stream in r.json()["data"]["result"]:
            labels = stream.get("stream") or {}
            for stamp, line in stream.get("values") or []:
                level, message = self._split(str(line), labels)
                rows.append((datetime.fromtimestamp(int(stamp) / 1e9, UTC), level, message))
        rows.sort(key=lambda row: row[0], reverse=True)
        del rows[cfg.limit :]  # предел в Loki действует на каждый поток отдельно

        clusters = logs.cluster(rows)
        top = logs.rank(clusters, start, end, cfg.top)
        head = (
            f"Всего строк за окно: {max(total, len(rows))}, разобрано последних {len(rows)}, "
            f"разных шаблонов: {len(clusters)}, показано {len(top)}."
        )
        quiet = logs.silence([ts for ts, _, _ in rows], end)
        if quiet:
            head += "\n" + quiet
        text = head + "\n" + (logs.render(top, start, end) if top else "строк нет")
        return [Evidence(self.name, cfg.title, text, {"lines": len(rows), "templates": len(clusters)})]

    async def discover(self, system_map: SystemMap) -> None:
        """При подключении: кто пишет логи и к кому эти сервисы не могли достучаться за последний час."""
        if not system_map.auto:
            return
        end = datetime.now(UTC)
        start = end - timedelta(hours=1)
        async with httpx.AsyncClient(
            timeout=self.cfg.timeout_s, auth=self.auth, headers=self.headers, transport=self._transport
        ) as client:
            for label in STREAM_LABELS:
                if label in ("pod", "instance", "host"):
                    continue  # это не имена сервисов
                values = await self._label_values(client, label, start, end)
                if not values:
                    continue
                for name in sorted(values)[:200]:
                    if system_map.named(name) is None and not any(c.name == name for c in system_map.components):
                        system_map.components.append(Component(NO_NAMESPACE, name, LOGS_ONLY))
                        if NO_NAMESPACE not in system_map.namespaces:
                            system_map.namespaces.append(NO_NAMESPACE)
                r = await client.get(
                    f"{self.url}/loki/api/v1/query_range",
                    params={
                        "query": f'{{{label}=~".+"}} |~ "(?i){FAILURES}"',
                        "start": _ns(start),
                        "end": _ns(end),
                        "limit": 500,
                        "direction": "backward",
                    },
                )
                r.raise_for_status()
                for stream in r.json()["data"]["result"]:
                    source = str((stream.get("stream") or {}).get(label, ""))
                    for _, line in stream.get("values") or []:
                        _, message = self._split(str(line), stream.get("stream") or {})
                        for target, (port, example) in extract(message).items():
                            if source and target != source.lower():
                                system_map.found_links.append((source, target, port, example))
                break  # одной метки с именами сервисов достаточно

    async def _total(self, client: httpx.AsyncClient, selector: str, start: datetime, end: datetime) -> int:
        """Сколько строк было за окно на самом деле: выборка ограничена пределом, а знать полный объём полезно."""
        seconds = max(int((end - start).total_seconds()), 1)
        try:
            r = await client.get(
                f"{self.url}/loki/api/v1/query",
                params={"query": f"sum(count_over_time({selector}[{seconds}s]))", "time": _ns(end)},
            )
            r.raise_for_status()
            result = r.json()["data"]["result"]
            return int(float(result[0]["value"][1])) if result else 0
        except (httpx.HTTPError, KeyError, ValueError, IndexError):
            return 0

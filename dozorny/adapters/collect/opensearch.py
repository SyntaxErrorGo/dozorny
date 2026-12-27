"""Логи из OpenSearch и Elasticsearch. Подходит и для индексов, в которые пишет Graylog."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

from ...core.links import FAILURE_WORDS, extract
from ...core.models import Alert, Evidence
from ...core.sysmap import LOGS_ONLY, NO_NAMESPACE, Component, SystemMap
from ...reduce import logs

# В каких полях записи обычно лежит имя сервиса. Берётся первое непустое.
SERVICE_FIELDS = (
    "service", "service.name", "app", "job", "container_name", "kubernetes.container_name", "kubernetes.labels.app",
)  # fmt: skip


def _field(source: dict[str, object], path: str) -> str:
    value: object = source.get(path)
    if value is None:
        value = source
        for part in path.split("."):
            value = value.get(part) if isinstance(value, dict) else None
    return str(value) if value not in (None, "") and not isinstance(value, dict) else ""


class OpenSearchConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["opensearch"]
    url: str
    index: str = "logs-*"
    time_field: str = "@timestamp"
    # Одно поле или список: берётся первое непустое. В одном индексе у сервисов текст часто лежит
    # в msg или message, а у базы и очереди, которые пишут не в JSON, в поле log.
    message_field: str | list[str] = "message"
    title: str = "Логи за окно, свёрнутые в шаблоны (время в UTC)"
    level_field: str = "level"
    # Отбор строк запросом Lucene с метками алерта, например 'kubernetes.pod_name:"$pod"'.
    # auto: строки, в которых встречается имя сервиса, пода или хоста из алерта.
    filter: str = "*"
    limit: int = Field(default=2000, gt=0, le=10000)
    top: int = Field(default=15, gt=0)
    timeout_s: float = Field(default=20, gt=0)
    user: str | None = None
    password_env: str = "OPENSEARCH_PASSWORD"


class OpenSearchCollector:
    name = "opensearch"
    config_model = OpenSearchConfig

    def __init__(self, cfg: OpenSearchConfig, transport: httpx.AsyncBaseTransport | None = None):
        self.cfg = cfg
        self.url = cfg.url.rstrip("/")
        self.auth = (cfg.user, os.environ.get(cfg.password_env, "")) if cfg.user else None
        self.message_fields = [cfg.message_field] if isinstance(cfg.message_field, str) else cfg.message_field
        self._transport = transport  # подменяется в тестах

    def _message(self, source: dict[str, object]) -> str:
        for name in self.message_fields:
            value = source.get(name)
            if value not in (None, ""):
                return str(value)
        return ""

    async def collect(self, alert: Alert, start: datetime, end: datetime) -> list[Evidence]:
        cfg = self.cfg
        # Фильтр про под не подходит алерту про сервис и наоборот: такой источник молча пропускается.
        if cfg.filter == "auto":
            subjects = [s.replace("\\", " ").replace('"', " ") for s in alert.subject_values()]
            query = " OR ".join(f'"{s}"' for s in subjects) or "*"
        elif alert.missing_labels(cfg.filter):
            return []
        else:
            query = alert.render(cfg.filter)
        body = {
            "size": cfg.limit,
            "track_total_hits": True,
            "sort": [{cfg.time_field: "desc"}],
            "query": {
                "bool": {
                    "filter": [
                        {"range": {cfg.time_field: {"gte": start.isoformat(), "lte": end.isoformat()}}},
                        {"query_string": {"query": query}},
                    ]
                }
            },
        }
        async with httpx.AsyncClient(timeout=cfg.timeout_s, auth=self.auth, transport=self._transport) as client:
            r = await client.post(f"{self.url}/{cfg.index}/_search", json=body)
            r.raise_for_status()
        data = r.json()["hits"]
        rows: list[tuple[datetime, str, str]] = []
        for hit in data["hits"]:
            src = hit["_source"]
            try:
                ts = datetime.fromisoformat(str(src[cfg.time_field]).replace("Z", "+00:00"))
            except (KeyError, ValueError):
                continue
            rows.append((ts, str(src.get(cfg.level_field, "")), self._message(src)))
        total = data["total"]["value"]
        clusters = logs.cluster(rows)
        top = logs.rank(clusters, start, end, cfg.top)
        head = (
            f"Всего строк за окно: {total}, разобрано последних {len(rows)}, "
            f"разных шаблонов: {len(clusters)}, показано {len(top)}."
        )
        quiet = logs.silence([ts for ts, _, _ in rows], end)
        if quiet:
            head += "\n" + quiet
        text = head + "\n" + (logs.render(top, start, end) if top else "строк нет")
        stats = {"lines": len(rows), "templates": len(clusters)}
        return [Evidence(self.name, cfg.title, text, stats)]

    async def discover(self, system_map: SystemMap) -> None:
        """При подключении: кто пишет логи и к кому эти сервисы не могли достучаться за последний час."""
        if not system_map.auto:
            return
        cfg = self.cfg
        end = datetime.now(UTC)
        body = {
            "size": 500,
            "sort": [{cfg.time_field: "desc"}],
            "query": {
                "bool": {
                    "filter": [
                        {
                            "range": {
                                cfg.time_field: {"gte": (end - timedelta(hours=1)).isoformat(), "lte": end.isoformat()}
                            }
                        },
                        {"query_string": {"query": " OR ".join(f'"{w}"' for w in FAILURE_WORDS)}},
                    ]
                }
            },
        }
        async with httpx.AsyncClient(timeout=cfg.timeout_s, auth=self.auth, transport=self._transport) as client:
            r = await client.post(f"{self.url}/{cfg.index}/_search", json=body)
            r.raise_for_status()
        for hit in r.json()["hits"]["hits"]:
            src = hit.get("_source") or {}
            source = next((v for v in (_field(src, f) for f in SERVICE_FIELDS) if v), "")
            if not source:
                continue
            if not any(c.name == source for c in system_map.components):
                system_map.components.append(Component(NO_NAMESPACE, source, LOGS_ONLY))
                if NO_NAMESPACE not in system_map.namespaces:
                    system_map.namespaces.append(NO_NAMESPACE)
            for target, (port, example) in extract(self._message(src)).items():
                if target != source.lower():
                    system_map.found_links.append((source, target, port, example))

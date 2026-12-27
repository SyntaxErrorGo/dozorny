"""Логи из OpenSearch и Elasticsearch. Подходит и для индексов, в которые пишет Graylog."""

from __future__ import annotations

import os
from datetime import datetime
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

from ...core.models import Alert, Evidence
from ...reduce import logs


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

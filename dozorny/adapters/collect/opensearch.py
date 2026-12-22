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
    message_field: str = "message"
    level_field: str = "level"
    filter: str = "*"
    limit: int = Field(default=2000, gt=0, le=10000)
    top: int = Field(default=15, gt=0)
    timeout_s: float = Field(default=20, gt=0)
    user: str | None = None
    password_env: str = "OPENSEARCH_PASSWORD"


class OpenSearchCollector:
    name = "opensearch"
    config_model = OpenSearchConfig

    def __init__(self, cfg: OpenSearchConfig):
        self.cfg = cfg
        self.url = cfg.url.rstrip("/")
        self.auth = (cfg.user, os.environ.get(cfg.password_env, "")) if cfg.user else None

    async def collect(self, alert: Alert, start: datetime, end: datetime) -> list[Evidence]:
        cfg = self.cfg
        body = {
            "size": cfg.limit,
            "track_total_hits": True,
            "sort": [{cfg.time_field: "desc"}],
            "query": {
                "bool": {
                    "filter": [
                        {"range": {cfg.time_field: {"gte": start.isoformat(), "lte": end.isoformat()}}},
                        {"query_string": {"query": alert.render(cfg.filter)}},
                    ]
                }
            },
        }
        async with httpx.AsyncClient(timeout=cfg.timeout_s, auth=self.auth) as client:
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
            rows.append((ts, str(src.get(cfg.level_field, "")), str(src.get(cfg.message_field, ""))))
        total = data["total"]["value"]
        clusters = logs.cluster(rows)
        top = logs.rank(clusters, start, end, cfg.top)
        head = (
            f"Всего строк за окно: {total}, разобрано последних {len(rows)}, "
            f"разных шаблонов: {len(clusters)}, показано {len(top)}."
        )
        text = head + "\n" + (logs.render(top, start, end) if top else "строк нет")
        stats = {"lines": len(rows), "templates": len(clusters)}
        return [Evidence(self.name, "Логи за окно, свёрнутые в шаблоны (время в UTC)", text, stats)]

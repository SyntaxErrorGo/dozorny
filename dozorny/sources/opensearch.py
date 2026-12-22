from __future__ import annotations

from datetime import datetime

import httpx

from .. import logs
from ..models import Alert, Evidence
from .base import fill


class OpenSearchSource:
    """Логи из OpenSearch. Подходит и для индексов, в которые пишет Graylog."""

    name = "opensearch"

    def __init__(self, cfg: dict):
        self.url = cfg["url"].rstrip("/")
        self.index = cfg.get("index", "logs-*")
        self.time_field = cfg.get("time_field", "@timestamp")
        self.message_field = cfg.get("message_field", "message")
        self.level_field = cfg.get("level_field", "level")
        self.filter = cfg.get("filter", "*")
        self.limit = int(cfg.get("limit", 2000))
        self.top = int(cfg.get("top", 15))
        self.timeout = float(cfg.get("timeout_s", 20))
        self.auth = (cfg["user"], cfg.get("password", "")) if cfg.get("user") else None

    async def collect(self, alert: Alert, start: datetime, end: datetime) -> list[Evidence]:
        body = {
            "size": self.limit,
            "track_total_hits": True,
            "sort": [{self.time_field: "desc"}],
            "query": {
                "bool": {
                    "filter": [
                        {"range": {self.time_field: {"gte": start.isoformat(), "lte": end.isoformat()}}},
                        {"query_string": {"query": fill(self.filter, alert)}},
                    ]
                }
            },
        }
        async with httpx.AsyncClient(timeout=self.timeout, auth=self.auth) as client:
            r = await client.post(f"{self.url}/{self.index}/_search", json=body)
            r.raise_for_status()
        data = r.json()["hits"]
        rows = []
        for hit in data["hits"]:
            src = hit["_source"]
            try:
                ts = datetime.fromisoformat(str(src[self.time_field]).replace("Z", "+00:00"))
            except (KeyError, ValueError):
                continue
            rows.append((ts, str(src.get(self.level_field, "")), str(src.get(self.message_field, ""))))
        total = data["total"]["value"]
        clusters = logs.cluster(rows)
        top = logs.rank(clusters, start, end, self.top)
        head = f"Всего строк за окно: {total}, разобрано последних {len(rows)}, разных шаблонов: {len(clusters)}, показано {len(top)}."
        text = head + "\n" + (logs.render(top, start, end) if top else "строк нет")
        return [Evidence("opensearch", "Логи за окно, свёрнутые в шаблоны (время в UTC)", text, {"lines": len(rows), "templates": len(clusters)})]

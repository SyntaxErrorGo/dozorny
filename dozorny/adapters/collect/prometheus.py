"""Метрики из Prometheus и совместимых с ним систем (VictoriaMetrics, Thanos, Mimir)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

from ...core.models import Alert, Evidence
from ...reduce.series import summarize


class Query(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    expr: str


class PrometheusConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["prometheus"]
    url: str
    queries: list[Query] = Field(min_length=1)
    step_s: int = Field(default=15, gt=0)
    timeout_s: float = Field(default=15, gt=0)
    max_series: int = Field(default=5, gt=0)


class PrometheusCollector:
    name = "prometheus"
    config_model = PrometheusConfig

    def __init__(self, cfg: PrometheusConfig):
        self.cfg = cfg
        self.url = cfg.url.rstrip("/")

    async def collect(self, alert: Alert, start: datetime, end: datetime) -> list[Evidence]:
        lines: list[str] = []
        async with httpx.AsyncClient(timeout=self.cfg.timeout_s) as client:
            for q in self.cfg.queries:
                r = await client.get(
                    f"{self.url}/api/v1/query_range",
                    params={
                        "query": alert.render(q.expr),
                        "start": start.timestamp(),
                        "end": end.timestamp(),
                        "step": self.cfg.step_s,
                    },
                )
                r.raise_for_status()
                result = r.json()["data"]["result"]
                if not result:
                    lines.append(f"{q.name}: нет данных")
                for series in result[: self.cfg.max_series]:
                    labels = ",".join(f"{k}={v}" for k, v in series["metric"].items() if k != "__name__")
                    points = [(float(t), float(v)) for t, v in series["values"]]
                    suffix = f" ({labels})" if labels else ""
                    lines.append(f"{q.name}{suffix}: {summarize(points)}")
        return [Evidence(self.name, "Метрики за окно (время в UTC)", "\n".join(lines), {"series": len(lines)})]

"""Метрики из Prometheus и совместимых с ним систем (VictoriaMetrics, Thanos, Mimir)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

from ...core.models import Alert, Evidence
from ...core.sysmap import AlertRule, SystemMap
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

    def __init__(self, cfg: PrometheusConfig, transport: httpx.AsyncBaseTransport | None = None):
        self.cfg = cfg
        self.url = cfg.url.rstrip("/")
        self._transport = transport  # подменяется в тестах

    async def collect(self, alert: Alert, start: datetime, end: datetime) -> list[Evidence]:
        # Запрос выполняется, только если у алерта есть все метки, которые в нём упомянуты.
        queries = [q for q in self.cfg.queries if not alert.missing_labels(q.expr)]
        if not queries:
            return []
        lines: list[str] = []
        async with httpx.AsyncClient(timeout=self.cfg.timeout_s, transport=self._transport) as client:
            for q in queries:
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
                    lines.append(f"{q.name}{suffix}: {summarize(points, start.timestamp())}")
        return [Evidence(self.name, "Метрики за окно (время в UTC)", "\n".join(lines), {"series": len(lines)})]

    async def discover(self, system_map: SystemMap) -> None:
        """Отмечает на карте, кого опрашивает мониторинг, и какие алерты настроены."""
        async with httpx.AsyncClient(timeout=self.cfg.timeout_s, transport=self._transport) as client:
            targets = (await client.get(f"{self.url}/api/v1/targets", params={"state": "active"})).json()
            rules = (await client.get(f"{self.url}/api/v1/rules", params={"type": "alert"})).json()
        for target in targets["data"]["activeTargets"]:
            labels = target.get("labels") or {}
            ns, job = labels.get("namespace"), labels.get("job")
            if ns not in system_map.namespaces or not job:
                continue
            pod = labels.get("pod", "")
            for component in system_map.components:
                if component.namespace != ns:
                    continue
                mine = labels.get("service") == component.name or pod.startswith(component.name + "-")
                if mine and job not in component.metrics_jobs:
                    component.metrics_jobs.append(job)
        for group in rules["data"]["groups"]:
            for rule in group.get("rules") or []:
                ns = (rule.get("labels") or {}).get("namespace")
                if ns is None:
                    ns = next((n for n in system_map.namespaces if f'namespace="{n}"' in rule.get("query", "")), None)
                if ns in system_map.namespaces:
                    summary = (rule.get("annotations") or {}).get("summary", "")
                    system_map.alerts.append(AlertRule(str(rule.get("name")), str(ns), str(summary)))

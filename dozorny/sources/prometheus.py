from __future__ import annotations

import math
from datetime import datetime, timezone
from statistics import median

import httpx

from ..models import Alert, Evidence
from .base import fill


def summarize(points: list[tuple[float, float]]) -> str:
    """Ряд из сотни точек превращается в одну строку, понятную модели."""
    points = [(t, v) for t, v in points if not math.isnan(v) and not math.isinf(v)]
    if not points:
        return "нет данных"
    values = [v for _, v in points]
    hhmm = lambda t: datetime.fromtimestamp(t, timezone.utc).strftime("%H:%M:%S")
    t_max, v_max = max(points, key=lambda p: p[1])
    base = median(values[: max(1, len(values) // 3)])
    line = f"в начале окна {values[0]:.4g}, типичное до сбоя {base:.4g}, максимум {v_max:.4g} в {hhmm(t_max)}, сейчас {values[-1]:.4g}"
    threshold = max(base * 2, base + 1e-9)
    for t, v in points:
        if v > threshold and v_max > threshold:
            line += f"; рост начался в {hhmm(t)}"
            break
    return line


class PrometheusSource:
    name = "prometheus"

    def __init__(self, cfg: dict):
        self.url = cfg["url"].rstrip("/")
        self.queries = cfg.get("queries") or []
        self.step = int(cfg.get("step_s", 15))
        self.timeout = float(cfg.get("timeout_s", 15))

    async def collect(self, alert: Alert, start: datetime, end: datetime) -> list[Evidence]:
        lines = []
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            for q in self.queries:
                expr = fill(q["expr"], alert)
                r = await client.get(
                    f"{self.url}/api/v1/query_range",
                    params={"query": expr, "start": start.timestamp(), "end": end.timestamp(), "step": self.step},
                )
                r.raise_for_status()
                result = r.json()["data"]["result"]
                if not result:
                    lines.append(f"{q['name']}: нет данных")
                for series in result[:5]:
                    labels = ",".join(f"{k}={v}" for k, v in series["metric"].items() if k != "__name__")
                    points = [(float(t), float(v)) for t, v in series["values"]]
                    suffix = f" ({labels})" if labels else ""
                    lines.append(f"{q['name']}{suffix}: {summarize(points)}")
        return [Evidence("prometheus", "Метрики за окно (время в UTC)", "\n".join(lines), {"series": len(lines)})]

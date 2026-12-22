from __future__ import annotations

from .base import Source
from .opensearch import OpenSearchSource
from .prometheus import PrometheusSource

REGISTRY: dict[str, type] = {
    "prometheus": PrometheusSource,
    "opensearch": OpenSearchSource,
}


def build(configs: list[dict]) -> list[Source]:
    sources = []
    for cfg in configs:
        kind = cfg.get("type")
        if kind not in REGISTRY:
            raise ValueError(f"неизвестный тип источника: {kind!r}, доступны: {sorted(REGISTRY)}")
        sources.append(REGISTRY[kind](cfg))
    return sources

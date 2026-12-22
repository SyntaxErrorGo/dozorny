"""Источники данных. Новый источник: один файл с классом настроек и классом Collector и строка в REGISTRY."""

from __future__ import annotations

from typing import Any

from .opensearch import OpenSearchCollector
from .prometheus import PrometheusCollector

REGISTRY: dict[str, Any] = {
    PrometheusCollector.name: PrometheusCollector,
    OpenSearchCollector.name: OpenSearchCollector,
}

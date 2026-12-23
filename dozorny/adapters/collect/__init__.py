"""Источники данных. Новый источник: один файл с классом настроек и классом Collector и строка в REGISTRY."""

from __future__ import annotations

from typing import Any

from .kubernetes import KubernetesCollector
from .opensearch import OpenSearchCollector
from .prometheus import PrometheusCollector
from .zabbix import ZabbixCollector

REGISTRY: dict[str, Any] = {
    PrometheusCollector.name: PrometheusCollector,
    OpenSearchCollector.name: OpenSearchCollector,
    KubernetesCollector.name: KubernetesCollector,
    ZabbixCollector.name: ZabbixCollector,
}

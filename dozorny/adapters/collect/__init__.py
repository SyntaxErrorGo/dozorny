"""Источники данных. Новый источник: один файл с классом настроек и классом Collector и строка в REGISTRY."""

from __future__ import annotations

from typing import Any

from .docker import DockerCollector
from .kubernetes import KubernetesCollector
from .loki import LokiCollector
from .opensearch import OpenSearchCollector
from .prometheus import PrometheusCollector
from .zabbix import ZabbixCollector

REGISTRY: dict[str, Any] = {
    PrometheusCollector.name: PrometheusCollector,
    OpenSearchCollector.name: OpenSearchCollector,
    LokiCollector.name: LokiCollector,
    KubernetesCollector.name: KubernetesCollector,
    DockerCollector.name: DockerCollector,
    ZabbixCollector.name: ZabbixCollector,
}

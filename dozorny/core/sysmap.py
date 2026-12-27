"""Карта системы: что агент узнал об окружении, осмотревшись в нём сам."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any

SEEN_IN_LOGS = "замечен в логах"  # вид сервиса, о котором мониторинг не знает: его выдали чужие ошибки подключения
NO_NAMESPACE = ""  # сервисы вне Kubernetes: у них нет namespace, на карте они идут одной группой


@dataclass
class Component:
    """Один сервис системы: деплоймент, StatefulSet и так далее."""

    namespace: str
    name: str
    kind: str
    replicas: int | None = None
    containers: list[str] = field(default_factory=list)
    images: list[str] = field(default_factory=list)
    memory_limits: dict[str, str] = field(default_factory=dict)
    depends_on: list[str] = field(default_factory=list)  # на кого ссылается в настройках
    metrics_jobs: list[str] = field(default_factory=list)  # под какими job его опрашивает мониторинг
    down: int = 0  # сколько его экземпляров не отвечает мониторингу
    # Связи, которые dozorny заметил сам по ошибкам в логах: к кому обращается и строка, где это видно.
    learned: dict[str, str] = field(default_factory=dict)


@dataclass
class AlertRule:
    name: str
    namespace: str
    summary: str = ""


@dataclass
class SystemMap:
    discovered_at: datetime
    namespaces: list[str]
    components: list[Component] = field(default_factory=list)
    alerts: list[AlertRule] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)  # что осмотреть не удалось
    auto: bool = False  # namespace не заданы, карта строится по тому, что знает мониторинг

    def component(self, namespace: str, name: str) -> Component | None:
        return next((c for c in self.components if c.namespace == namespace and c.name == name), None)

    def to_json(self) -> dict[str, Any]:
        data = asdict(self)
        data["discovered_at"] = self.discovered_at.isoformat()
        return data

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> SystemMap:
        return cls(
            discovered_at=datetime.fromisoformat(data["discovered_at"]),
            namespaces=list(data["namespaces"]),
            components=[Component(**c) for c in data.get("components", [])],
            alerts=[AlertRule(**a) for a in data.get("alerts", [])],
            notes=list(data.get("notes", [])),
            auto=bool(data.get("auto", False)),
        )

    def describe(self, namespace: str) -> str:
        """Описание одного namespace обычным текстом. Его читает модель, а в интерфейсе человек."""
        parts = [c for c in self.components if c.namespace == namespace]
        if not parts:
            return ""
        where = f"Namespace {namespace}" if namespace else "Сервисы, которые опрашивает мониторинг"
        lines = [f"Карта системы, собрана автоматически {self.discovered_at:%Y-%m-%d %H:%M} UTC. {where}:"]
        for c in sorted(parts, key=lambda c: c.name):
            facts = [c.kind]
            if c.replicas is not None:
                facts.append(f"реплик {c.replicas}")
            if len(c.containers) > 1:
                facts.append("контейнеры " + ", ".join(c.containers))
            if c.depends_on:
                seen = [f"{d} (замечено в логах)" if d in c.learned else d for d in c.depends_on]
                facts.append("обращается к " + ", ".join(seen))
            if c.down:
                facts.append(f"мониторингу не отвечает {c.down} из {c.replicas}")
            if not namespace and c.metrics_jobs == [c.name]:
                pass  # сервис и есть этот job, повторять незачем
            elif c.metrics_jobs:
                facts.append("метрики под job " + ", ".join(c.metrics_jobs))
            else:
                facts.append("мониторинг его не опрашивает")
            if c.memory_limits:
                facts.append("лимит памяти " + ", ".join(f"{k} {v}" for k, v in c.memory_limits.items()))
            lines.append(f"- {c.name}: " + "; ".join(facts))
        alerts = sorted({a.name for a in self.alerts if a.namespace == namespace})
        if alerts:
            whom = "этого namespace" if namespace else "них"
            lines.append(f"Алерты, настроенные для {whom}: " + ", ".join(alerts))
        return "\n".join(lines)

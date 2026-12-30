"""Карта системы: что агент узнал об окружении, осмотревшись в нём сам."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any

DOCKER_KIND = "контейнер Docker"
HOST_KIND = "сервер"
K8S_NODE_KIND = "узел Kubernetes"
ZABBIX_HOST_KIND = "хост Zabbix"
HOSTS = "серверы"  # группа карты, в которой лежат серверы и узлы кластера
LOGS_ONLY = "пишет логи"  # вид сервиса, о котором известно только то, что он пишет логи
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
    down: int = 0  # сколько его экземпляров не отвечает мониторингу или упало
    stopped: int = 0  # сколько остановлено командой: это чьё-то решение, а не авария
    started_at: str = ""  # когда запущен в последний раз, если источник это знает
    facts: list[str] = field(default_factory=list)  # что ещё известно: ядра, память, занятость диска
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
    # Связи, которые источники нашли при осмотре: (кто, к кому, порт, строка лога). Сохраняются отдельно от карты.
    found_links: list[tuple[str, str, str, str]] = field(default_factory=list)

    def named(self, name: str) -> Component | None:
        """Сервис с таким именем, если он на карте один. Нужен, когда namespace неизвестен."""
        found = [c for c in self.components if c.name == name]
        return found[0] if len(found) == 1 else None

    def home(self, labels: dict[str, str], subjects: list[str]) -> str:
        """В какой группе карты живёт сервис, о котором алерт. У алерта вне Kubernetes метки namespace нет."""
        if "namespace" in labels:
            return labels["namespace"]
        # Алерт от присмотра за Docker несёт имя проекта: по нему db из одного проекта не спутать с db из другого.
        if labels.get("project") in {c.namespace for c in self.components}:
            return labels["project"]
        for name in subjects:
            found = self.named(name)
            if found is not None:
                return found.namespace
        job = labels.get("job")
        owner = next((c for c in self.components if job and job in c.metrics_jobs), None)
        return owner.namespace if owner else NO_NAMESPACE

    def component(self, namespace: str, name: str) -> Component | None:
        return next((c for c in self.components if c.namespace == namespace and c.name == name), None)

    def title(self, namespace: str) -> str:
        """Название группы на карте для человека."""
        kinds = {c.kind for c in self.components if c.namespace == namespace}
        if namespace == HOSTS:
            return "Серверы"
        if DOCKER_KIND in kinds:
            return f"Проект {namespace}" if namespace else "Контейнеры вне проектов"
        return f"Namespace {namespace}" if namespace else "Сервисы"

    def to_json(self) -> dict[str, Any]:
        data = asdict(self)
        del data["found_links"]  # это не часть карты, а находки одного осмотра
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
        docker = any(c.kind == DOCKER_KIND for c in parts)
        if namespace == HOSTS:
            where = "Серверы"
        elif not namespace:
            where = "Контейнеры Docker вне проектов" if docker else "Сервисы, которые опрашивает мониторинг"
        elif docker:
            where = f"Проект Docker {namespace}"
        else:
            where = f"Namespace {namespace}"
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
            if c.stopped:
                facts.append(f"остановлен командой {c.stopped} из {c.replicas}")
            if c.down and c.kind == DOCKER_KIND:
                facts.append(f"упал {c.down} из {c.replicas}")
            elif c.down:
                facts.append(f"мониторингу не отвечает {c.down} из {c.replicas}")
            if not namespace and c.metrics_jobs == [c.name]:
                pass  # сервис и есть этот job, повторять незачем
            elif c.metrics_jobs:
                facts.append("метрики под job " + ", ".join(c.metrics_jobs))
            else:
                facts.append("мониторинг его не опрашивает")
            if c.memory_limits:
                facts.append("лимит памяти " + ", ".join(f"{k} {v}" for k, v in c.memory_limits.items()))
            if c.kind in (HOST_KIND, K8S_NODE_KIND, ZABBIX_HOST_KIND):
                # у сервера нет реплик и job: про него важно железо и что с ним не так
                facts = [c.kind, *c.facts] + ([f"не отвечает {c.down}"] if c.down else [])
            lines.append(f"- {c.name}: " + "; ".join(facts))
        alerts = sorted({a.name for a in self.alerts if a.namespace == namespace})
        if alerts:
            whom = "этого namespace" if namespace and not docker else "них"
            lines.append(f"Алерты, настроенные для {whom}: " + ", ".join(alerts))
        return "\n".join(lines)

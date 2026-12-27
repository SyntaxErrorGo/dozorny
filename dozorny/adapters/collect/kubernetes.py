"""Kubernetes: события, состояние подов и осмотр системы. Только чтение, через обычный HTTP API кластера."""

from __future__ import annotations

import asyncio
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

from ...core.models import Alert, Evidence
from ...core.sysmap import HOSTS, K8S_NODE_KIND, Component, SystemMap
from ...reduce import events as ev

SA = "/var/run/secrets/kubernetes.io/serviceaccount"
WORKLOADS = {"deployments": "Deployment", "statefulsets": "StatefulSet", "daemonsets": "DaemonSet"}


class KubernetesConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["kubernetes"]
    namespace: str = "$namespace"  # берётся из метки алерта
    title: str = "Kubernetes: события и состояние подов (время в UTC)"
    # По умолчанию настройки пода внутри кластера: адрес API и учётка сервиса.
    url: str = "https://kubernetes.default.svc"
    token_file: str = f"{SA}/token"
    ca_file: str = f"{SA}/ca.crt"
    timeout_s: float = Field(default=10, gt=0)
    max_events: int = Field(default=20, gt=0)
    # Какие namespace осматривать при построении карты. Задаётся из раздела discovery конфига.
    discover_namespaces: list[str] = []


def _time(value: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")) if value else None
    except ValueError:
        return None


class KubernetesCollector:
    name = "kubernetes"
    config_model = KubernetesConfig

    def __init__(self, cfg: KubernetesConfig, transport: httpx.AsyncBaseTransport | None = None):
        self.cfg = cfg
        self.url = cfg.url.rstrip("/")
        self._transport = transport  # подменяется в тестах

    def _client(self) -> httpx.AsyncClient:
        headers = {}
        token = Path(self.cfg.token_file)
        if token.is_file():
            # токен читается при каждом запросе: кластер его периодически обновляет
            headers["Authorization"] = f"Bearer {token.read_text().strip()}"
        verify: str | bool = self.cfg.ca_file if Path(self.cfg.ca_file).is_file() else True
        if self._transport is not None:
            return httpx.AsyncClient(timeout=self.cfg.timeout_s, headers=headers, transport=self._transport)
        return httpx.AsyncClient(timeout=self.cfg.timeout_s, headers=headers, verify=verify)

    async def _items(self, client: httpx.AsyncClient, path: str) -> list[dict[str, Any]]:
        r = await client.get(f"{self.url}{path}")
        r.raise_for_status()
        items = r.json().get("items") or []
        return [i for i in items if isinstance(i, dict)]

    # --- сбор данных по алерту ---

    async def collect(self, alert: Alert, start: datetime, end: datetime) -> list[Evidence]:
        if alert.missing_labels(self.cfg.namespace):
            # алерт про сам узел кластера: namespace у него нет, а состояние узла сказать можем
            node = alert.labels.get("node", "")
            if not node:
                return []
            async with self._client() as client:
                lines = await self._node_lines(client, {node})
            if not lines:
                return []
            return [
                Evidence(
                    self.name, self.cfg.title, "Узлы с проблемами:\n" + "\n".join(lines), {"problem_nodes": len(lines)}
                )
            ]
        ns = alert.render(self.cfg.namespace)
        async with self._client() as client:
            raw_events, pods, deployments, statefulsets = await asyncio.gather(
                self._items(client, f"/api/v1/namespaces/{ns}/events"),
                self._items(client, f"/api/v1/namespaces/{ns}/pods"),
                self._items(client, f"/apis/apps/v1/namespaces/{ns}/deployments"),
                self._items(client, f"/apis/apps/v1/namespaces/{ns}/statefulsets"),
            )
        # Верхней границы нет намеренно: Kubernetes хранит повторяющееся событие одной записью и двигает
        # её время вперёд. Событие, начавшееся в окне и повторившееся позже, иначе пропало бы.
        events = [e for e in map(self._event, raw_events) if e is not None and e.at >= start]
        workloads = self._workload_lines(deployments, "Deployment") + self._workload_lines(statefulsets, "StatefulSet")
        pod_lines = [line for pod in pods for line in self._pod_lines(pod, start)]
        text = "\n".join(
            [
                f"События в namespace {ns} с начала окна:",
                ev.render(events, self.cfg.max_events),
                "",
                "Сервисы, у которых реплик меньше нужного или задано ноль:",
                "\n".join(workloads) or "таких нет",
                "",
                "Поды с проблемами:",
                "\n".join(pod_lines) or "таких нет",
            ]
        )
        stats = {"events": len(events), "problem_pods": len(pod_lines)}
        # Узлы смотрим только те, на которых стоят проблемные поды, и тот, что назван в алерте.
        # Если с ними всё в порядке, в данные не добавляется ни строки.
        suspects = {str((p.get("spec") or {}).get("nodeName", "")) for p in pods if self._pod_lines(p, start)}
        suspects.add(alert.labels.get("node", ""))
        suspects.discard("")
        if suspects:
            async with self._client() as client:
                node_lines = await self._node_lines(client, suspects)
            if node_lines:
                text += "\n\nУзлы с проблемами:\n" + "\n".join(node_lines)
                stats["problem_nodes"] = len(node_lines)
        return [Evidence(self.name, self.cfg.title, text, stats)]

    @staticmethod
    def _node_troubles(node: dict[str, Any]) -> list[str]:
        """Что не так с узлом кластера, словами. Пусто, если он здоров."""
        names = {
            "MemoryPressure": "не хватает памяти (MemoryPressure)",
            "DiskPressure": "не хватает места на диске (DiskPressure)",
            "PIDPressure": "кончаются номера процессов (PIDPressure)",
            "NetworkUnavailable": "сеть узла не настроена (NetworkUnavailable)",
        }
        found = []
        for cond in (node.get("status") or {}).get("conditions") or []:
            kind, status = str(cond.get("type")), str(cond.get("status"))
            if kind == "Ready" and status != "True":
                since = _time(cond.get("lastTransitionTime"))
                found.append("не готов (NotReady)" + (f" с {since:%H:%M:%S}" if since else ""))
            elif kind in names and status == "True":
                found.append(names[kind])
        if (node.get("spec") or {}).get("unschedulable"):
            found.append("выведен из работы, новые поды на него не ставятся")
        return found

    async def _nodes(self, client: httpx.AsyncClient) -> list[dict[str, Any]]:
        """Узлы кластера. Пусто, если учётке не дано право их читать: это отдельное право на весь кластер."""
        try:
            return await self._items(client, "/api/v1/nodes")
        except Exception:  # узлы это дополнение: что бы ни случилось, остальной осмотр из-за них не срывается
            return []

    async def _node_lines(self, client: httpx.AsyncClient, names: set[str]) -> list[str]:
        lines = []
        for node in await self._nodes(client):
            name = str(node["metadata"]["name"])
            troubles = self._node_troubles(node) if name in names else []
            if troubles:
                lines.append(f"Узел {name}: " + ", ".join(troubles))
        return lines

    @staticmethod
    def _event(raw: dict[str, Any]) -> ev.Event | None:
        at = _time((raw.get("series") or {}).get("lastObservedTime")) or _time(raw.get("lastTimestamp"))
        at = at or _time(raw.get("eventTime"))
        at = at or _time((raw.get("metadata") or {}).get("creationTimestamp"))
        if at is None:
            return None
        obj = raw.get("involvedObject") or {}
        return ev.Event(
            at=at,
            type=str(raw.get("type", "Normal")),
            reason=str(raw.get("reason", "")),
            kind=str(obj.get("kind", "")),
            name=str(obj.get("name", "")),
            message=str(raw.get("message", "")),
            count=int(raw.get("count") or 1),
        )

    @staticmethod
    def _workload_lines(items: list[dict[str, Any]], kind: str) -> list[str]:
        lines = []
        for item in items:
            desired = (item.get("spec") or {}).get("replicas")
            status = item.get("status") or {}
            ready = int(status.get("availableReplicas") or status.get("readyReplicas") or 0)
            if desired is None or (desired != 0 and ready >= desired):
                continue
            name = item["metadata"]["name"]
            line = f"{kind} {name}: задано реплик {desired}, работает {ready}"
            changed = [_time(c.get("lastUpdateTime")) for c in status.get("conditions") or []]
            latest = max((c for c in changed if c is not None), default=None)
            if latest:
                line += f", последнее изменение состояния в {latest:%H:%M:%S}"
            lines.append(line)
        return lines

    @staticmethod
    def _pod_lines(pod: dict[str, Any], since: datetime) -> list[str]:
        name = pod["metadata"]["name"]
        status = pod.get("status") or {}
        lines = []
        phase = status.get("phase")
        if phase in ("Pending", "Failed", "Unknown"):
            reason = status.get("reason") or next(
                (c.get("reason") for c in status.get("conditions") or [] if c.get("status") == "False"), ""
            )
            lines.append(f"Pod {name}: состояние {phase}" + (f", причина {reason}" if reason else ""))
        for cs in status.get("containerStatuses") or []:
            facts = []
            waiting = (cs.get("state") or {}).get("waiting") or {}
            if waiting.get("reason") and waiting["reason"] != "ContainerCreating":
                facts.append(f"ждёт запуска, причина {waiting['reason']}")
            last = (cs.get("lastState") or {}).get("terminated") or {}
            finished = _time(last.get("finishedAt"))
            # Kubernetes помнит прошлое завершение контейнера бессрочно. Давнее к этому алерту не относится.
            if last and (waiting.get("reason") or (finished is not None and finished >= since)):
                when = f" в {finished:%H:%M:%S}" if finished else ""
                facts.append(
                    f"прошлый запуск завершился: {last.get('reason', '?')}, код {last.get('exitCode', '?')}{when}"
                )
            restarts = int(cs.get("restartCount") or 0)
            if facts or (restarts and not cs.get("ready", True)):
                facts.append(f"перезапусков {restarts}")
                lines.append(f"Pod {name}, контейнер {cs.get('name', '?')}: " + "; ".join(facts))
        return lines

    # --- осмотр системы ---

    async def discover(self, system_map: SystemMap) -> None:
        async with self._client() as client:
            targets = self.cfg.discover_namespaces or list(system_map.namespaces)
            if not targets and system_map.auto:
                targets = await self._namespaces(client)
                system_map.namespaces.extend(n for n in targets if n not in system_map.namespaces)
            for ns in targets:
                found = []
                for path, kind in WORKLOADS.items():
                    for item in await self._items(client, f"/apis/apps/v1/namespaces/{ns}/{path}"):
                        found.append((self._component(ns, kind, item), item))
                names = [c.name for c, _ in found]
                for component, item in found:
                    component.depends_on = self._references(item, [n for n in names if n != component.name])
                    system_map.components.append(component)
            for node in await self._nodes(client):
                capacity = (node.get("status") or {}).get("capacity") or {}
                facts = []
                if capacity.get("cpu"):
                    facts.append(f"ядер {capacity['cpu']}")
                memory = str(capacity.get("memory", ""))
                if memory.endswith("Ki") and memory[:-2].isdigit():
                    facts.append(f"память {int(memory[:-2]) / 2**20:.0f} ГиБ")
                troubles = self._node_troubles(node)
                host = Component(HOSTS, str(node["metadata"]["name"]), K8S_NODE_KIND, facts=facts + troubles)
                host.down = int(any(t.startswith("не готов") for t in troubles))
                system_map.components.append(host)
                if HOSTS not in system_map.namespaces:
                    system_map.namespaces.append(HOSTS)

    async def _namespaces(self, client: httpx.AsyncClient) -> list[str]:
        """Все namespace, кроме служебных. Если списка кластер не даёт, то один: тот, где запущен сам dozorny."""
        try:
            items = await self._items(client, "/api/v1/namespaces")
            names = [str(i["metadata"]["name"]) for i in items]
            return [n for n in names if not n.startswith("kube-")]
        except (httpx.HTTPError, KeyError):
            own = Path(f"{SA}/namespace")
            return [own.read_text().strip()] if own.is_file() else []

    @staticmethod
    def _component(ns: str, kind: str, item: dict[str, Any]) -> Component:
        spec = item.get("spec") or {}
        containers = ((spec.get("template") or {}).get("spec") or {}).get("containers") or []
        limits = {}
        for c in containers:
            memory = ((c.get("resources") or {}).get("limits") or {}).get("memory")
            if memory:
                limits[str(c.get("name"))] = str(memory)
        return Component(
            namespace=ns,
            name=item["metadata"]["name"],
            kind=kind,
            replicas=spec.get("replicas"),
            containers=[str(c.get("name")) for c in containers],
            images=[str(c.get("image")) for c in containers],
            memory_limits=limits,
        )

    @staticmethod
    def _references(item: dict[str, Any], others: list[str]) -> list[str]:
        """На какие соседние сервисы ссылаются настройки контейнеров. Значения секретов сюда не попадают."""
        containers = (((item.get("spec") or {}).get("template") or {}).get("spec") or {}).get("containers") or []
        values = " ".join(str(e.get("value", "")) for c in containers for e in c.get("env") or [])
        return sorted(n for n in others if re.search(rf"(?<![\w-]){re.escape(n)}(?![\w-])", values))

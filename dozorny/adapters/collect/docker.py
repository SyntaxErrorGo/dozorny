"""Docker: какие контейнеры есть на машине, в каком они состоянии и кто от кого зависит.

Работает через HTTP API Docker и только читает. Сам сокет Docker агенту давать нельзя: через него можно
запустить что угодно. Поэтому адрес здесь это прокладка, которая пропускает одни запросы на чтение
(например docker-socket-proxy с CONTAINERS=1), а не сокет.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

from ...core.models import Alert, Evidence
from ...core.sysmap import DOCKER_KIND, Component, SystemMap

PROJECT = "com.docker.compose.project"
SERVICE = "com.docker.compose.service"
DEPENDS = "com.docker.compose.depends_on"
_ADDRESS_KEY = re.compile(r"HOST|URL|URI|ADDR|ENDPOINT|SERVER|DSN|BROKER|UPSTREAM|TARGET|PEER", re.IGNORECASE)


class DockerConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["docker"]
    url: str
    # Только контейнеры этого проекта docker compose. Пусто: все контейнеры машины.
    project: str | None = None
    title: str = "Docker: что не так с контейнерами (время в UTC)"
    timeout_s: float = Field(default=10, gt=0)


def _when(value: str | None) -> datetime | None:
    """Время из ответа Docker. None, если контейнер ни разу не запускался или не останавливался."""
    if not value or value.startswith("0001"):
        return None
    try:
        return datetime.fromisoformat(value[:19] + "+00:00")
    except ValueError:
        return None


# Что значит код выхода: по нему видно, упал контейнер сам или его остановили.
EXIT_CODES = {0: "завершился сам или остановлен командой", 137: "убит сигналом KILL", 143: "остановлен сигналом TERM"}


def _memory(limit: int) -> str:
    return f"{limit // 2**20}Mi" if limit else ""


class _Box:
    """Один контейнер: только то, что нужно для карты и разбора. Значения переменных окружения сюда не попадают."""

    def __init__(self, listed: dict[str, Any], inspected: dict[str, Any]):
        labels = listed.get("Labels") or {}
        self.name = str((listed.get("Names") or ["/?"])[0]).lstrip("/")
        self.project = str(labels.get(PROJECT, ""))
        self.service = str(labels.get(SERVICE) or self.name)
        self.image = str(listed.get("Image", ""))
        self.running = listed.get("State") == "running"
        self.declared = [part.split(":")[0] for part in str(labels.get(DEPENDS, "")).split(",") if part]
        state = inspected.get("State") or {}
        self.status = str(state.get("Status", listed.get("State", "")))
        self.exit_code = state.get("ExitCode")
        self.oom = bool(state.get("OOMKilled"))
        self.health = str((state.get("Health") or {}).get("Status", ""))
        self.started, self.finished = _when(state.get("StartedAt")), _when(state.get("FinishedAt"))
        self.restarts = int(inspected.get("RestartCount") or 0)
        self.memory = _memory(int((inspected.get("HostConfig") or {}).get("Memory") or 0))
        # Переменные окружения нужны один раз: понять, к кому сервис обращается. Дальше они не хранятся.
        self._env = [
            tuple(str(e).split("=", 1)) for e in (inspected.get("Config") or {}).get("Env") or [] if "=" in str(e)
        ]

    def mentions(self, others: list[str]) -> list[str]:
        """Кого из соседей сервис называет в настройках как адрес, а не просто упоминает.

        Имя соседа часто совпадает с чем-то посторонним: у базы пользователь и сама база могут называться
        как сервис. Поэтому считается только имя в адресе (//имя, @имя, имя:порт) или в переменной,
        которая по названию хранит адрес.
        """
        found = []
        for name in others:
            word = rf"(?<![\w.-]){re.escape(name)}(?![\w-])"
            # В адресе вида //user:pass@host имя перед собачкой это пользователь, а не сервис: его не считаем.
            address = (
                rf"(//|@)(?![^/@\s]*@){re.escape(name)}(?![\w-])"
                rf"|(?<![\w.-]){re.escape(name)}:\d{{2,5}}\b"
            )
            for key, value in self._env:
                if re.search(address, value) or (_ADDRESS_KEY.search(key) and re.search(word, value)):
                    found.append(name)
                    break
        return found

    def trouble(self, start: datetime) -> str:
        """Что с контейнером не так, одной фразой. Пусто, если он просто работает: о таком модели знать незачем."""
        if not self.running:
            when = f" в {self.finished:%H:%M:%S}" if self.finished else ""
            if self.oom:
                return f"контейнер убит за превышение памяти{when} (OOMKilled)"
            code = self.exit_code if isinstance(self.exit_code, int) else 0
            return f"контейнер остановлен{when}, код выхода {code}: {EXIT_CODES.get(code, 'упал с ошибкой')}"
        if self.started and self.started >= start:
            why = ", до этого убит за превышение памяти (OOMKilled)" if self.oom else ""
            return f"контейнер перезапущен в {self.started:%H:%M:%S}, всего перезапусков {self.restarts}{why}"
        if self.health == "unhealthy":
            return "контейнер работает, но не проходит проверку здоровья"
        return ""


class DockerCollector:
    name = "docker"
    config_model = DockerConfig

    def __init__(self, cfg: DockerConfig, transport: httpx.AsyncBaseTransport | None = None):
        self.cfg = cfg
        self.url = cfg.url.rstrip("/")
        self._transport = transport  # подменяется в тестах

    async def _boxes(self) -> list[_Box]:
        async with httpx.AsyncClient(timeout=self.cfg.timeout_s, transport=self._transport) as client:
            r = await client.get(f"{self.url}/containers/json", params={"all": "1"})
            r.raise_for_status()
            boxes = []
            for listed in r.json():
                if self.cfg.project and (listed.get("Labels") or {}).get(PROJECT) != self.cfg.project:
                    continue
                detail = await client.get(f"{self.url}/containers/{listed['Id']}/json")
                boxes.append(_Box(listed, detail.json() if detail.status_code == 200 else {}))
        return boxes

    @staticmethod
    def _needs(box: _Box, boxes: list[_Box]) -> list[str]:
        """От кого зависит сервис: что записано в docker compose и кто из соседей упомянут в его настройках."""
        neighbours = sorted({b.service for b in boxes if b.project == box.project and b.service != box.service})
        return sorted({*[d for d in box.declared if d in neighbours], *box.mentions(neighbours)})

    async def collect(self, alert: Alert, start: datetime, end: datetime) -> list[Evidence]:
        subjects = alert.subject_values()
        if not subjects:
            return []
        boxes = await self._boxes()
        mine = [b for b in boxes if b.service in subjects or b.name in subjects]
        if not mine:
            return []  # алерт не про контейнер этой машины
        own = {b.service for b in mine}
        needed: set[str] = set()
        for box in mine:
            needed.update(self._needs(box, boxes))
        projects = {b.project for b in mine}
        lines = []
        # Сначала сам сервис, потом те, от кого он зависит. Попадают только те, с кем что-то не так.
        for box in sorted(boxes, key=lambda b: (b.service not in own, b.service)):
            if box.project not in projects or box.service not in own | needed:
                continue
            trouble = box.trouble(start)
            if trouble:
                whose = "" if box.service in own else f", от которого зависит {', '.join(sorted(own))}"
                lines.append(f"{box.service}{whose}: {trouble}")
        if not lines:
            return []  # все контейнеры работают как обычно: модели об этом знать незачем
        return [Evidence(self.name, self.cfg.title, "\n".join(lines), {"containers": len(lines)})]

    async def discover(self, system_map: SystemMap) -> None:
        boxes = await self._boxes()
        for box in boxes:
            component = system_map.component(box.project, box.service)
            if component is None:
                component = Component(box.project, box.service, DOCKER_KIND, replicas=0)
                system_map.components.append(component)
                if box.project not in system_map.namespaces:
                    system_map.namespaces.append(box.project)
            component.replicas = (component.replicas or 0) + 1
            if not box.running:
                # код 0 и остановка по сигналу это чьё-то решение. Всё остальное считаем падением.
                crashed = box.oom or (isinstance(box.exit_code, int) and box.exit_code not in (0, 137, 143))
                if crashed:
                    component.down += 1
                else:
                    component.stopped += 1
            if box.started and box.started.isoformat() > component.started_at:
                component.started_at = box.started.isoformat()
            if box.image and box.image not in component.images:
                component.images.append(box.image)
            if box.memory:
                component.memory_limits[box.service] = box.memory
            for need in self._needs(box, boxes):
                if need not in component.depends_on:
                    component.depends_on.append(need)


class DockerAlerts:
    """Присмотр за контейнерами: dozorny сам замечает, что контейнер упал, и заводит по нему расследование.

    Так под присмотром оказывается всё, что видно в Docker, даже то, что мониторинг не опрашивает.
    Тревога поднимается только по тому, что случилось само: убит за память, упал с ошибкой, перезапускается
    по кругу, не проходит проверку здоровья. Контейнер, остановленный командой, тревогой не считается.
    Лежит рядом с источником, потому что читает те же ответы Docker.
    """

    name = "docker"
    FRESH = timedelta(minutes=15)  # старые падения не поднимаем: при первом запуске их может быть много
    LOOP = 3  # столько перезапусков подряд это уже не случайность

    def __init__(
        self,
        url: str,
        project: str | None = None,
        timeout_s: float = 10,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        cfg = DockerConfig(type="docker", url=url, project=project, timeout_s=timeout_s)
        self._source = DockerCollector(cfg, transport)
        # С какого момента у контейнера тянется беда. Контейнер, который падает и перезапускается по кругу,
        # это одна беда, а не новая на каждом круге: расследование по ней нужно одно.
        self._since: dict[str, datetime] = {}

    def _trouble(self, box: _Box, now: datetime) -> tuple[str, str, datetime] | None:
        """Название беды, её важность и когда она случилась. None, если с контейнером всё в порядке."""
        if not box.running:
            if box.finished is None or now - box.finished > self.FRESH:
                return None
            if box.oom:
                return "Контейнер убит за превышение памяти", "critical", box.finished
            if isinstance(box.exit_code, int) and box.exit_code not in (0, 137, 143):
                return "Контейнер упал с ошибкой", "critical", box.finished
            return None  # остановлен штатно: это чьё-то решение, а не авария
        if box.restarts >= self.LOOP and box.started and now - box.started <= self.FRESH:
            return "Контейнер перезапускается по кругу", "high", box.started
        if box.health == "unhealthy" and box.started:
            return "Контейнер не проходит проверку здоровья", "warning", box.started
        return None

    async def firing(self) -> list[Alert]:
        now = datetime.now(UTC)
        alerts = []
        troubled = set()
        for box in await self._source._boxes():
            found = self._trouble(box, now)
            if found is None:
                continue
            title, severity, at = found
            troubled.add(box.name)
            since = self._since.setdefault(box.name, at)
            if box.restarts >= self.LOOP:
                # падает и поднимается снова: называем это одним именем, на каком бы шаге круга его ни застали
                title, severity = "Контейнер перезапускается по кругу", "high"
            labels = {"alertname": title, "service": box.service, "container": box.name, "severity": severity}
            labels["source"] = "docker"
            if box.project:
                labels["project"] = box.project
            summary = f"{title}: {box.service} ({box.trouble(at - self.FRESH) or box.status})"
            alerts.append(Alert(title, "firing", labels, {"summary": summary}, since, f"docker:{box.name}"))
        for name in set(self._since) - troubled:
            del self._since[name]  # беда кончилась: следующая будет новой
        return alerts

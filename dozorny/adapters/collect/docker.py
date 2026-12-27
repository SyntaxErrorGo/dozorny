"""Docker: какие контейнеры есть на машине, в каком они состоянии и кто от кого зависит.

Работает через HTTP API Docker и только читает. Сам сокет Docker агенту давать нельзя: через него можно
запустить что угодно. Поэтому адрес здесь это прокладка, которая пропускает одни запросы на чтение
(например docker-socket-proxy с CONTAINERS=1), а не сокет.
"""

from __future__ import annotations

import re
from datetime import datetime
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
    title: str = "Docker: состояние контейнеров сервиса и тех, от кого он зависит (время в UTC)"
    timeout_s: float = Field(default=10, gt=0)


def _clock(value: str | None) -> str:
    """Время из ответа Docker как ЧЧ:ММ:СС. Пусто, если контейнер ни разу не запускался или не останавливался."""
    if not value or value.startswith("0001"):
        return ""
    try:
        return f"{datetime.fromisoformat(value[:19] + '+00:00'):%H:%M:%S}"
    except ValueError:
        return ""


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
        self.started, self.finished = _clock(state.get("StartedAt")), _clock(state.get("FinishedAt"))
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
            address = rf"(//|@){re.escape(name)}(?![\w-])|(?<![\w.-]){re.escape(name)}:\d{{2,5}}\b"
            for key, value in self._env:
                if re.search(address, value) or (_ADDRESS_KEY.search(key) and re.search(word, value)):
                    found.append(name)
                    break
        return found

    def line(self) -> str:
        if self.running:
            facts = [f"работает с {self.started}" if self.started else "работает"]
            if self.health and self.health != "healthy":
                facts.append(f"проверка здоровья: {self.health}")
        else:
            facts = [f"НЕ РАБОТАЕТ ({self.status})"]
            if self.finished:
                facts.append(f"остановлен в {self.finished} с кодом {self.exit_code}")
            if self.oom:
                facts.append("убит за превышение памяти (OOMKilled)")
        if self.restarts:
            facts.append(f"перезапусков {self.restarts}")
        if self.memory:
            facts.append(f"лимит памяти {self.memory}")
        return f"{self.service} (контейнер {self.name}): " + ", ".join(facts)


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
        wanted = {b.service for b in mine}
        for box in mine:
            wanted.update(self._needs(box, boxes))
        projects = {b.project for b in mine}
        shown = [b for b in boxes if b.service in wanted and b.project in projects]
        lines = [b.line() for b in sorted(shown, key=lambda b: (b.service not in {m.service for m in mine}, b.service))]
        return [Evidence(self.name, self.cfg.title, "\n".join(lines), {"containers": len(shown)})]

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
                component.down += 1
            if box.image and box.image not in component.images:
                component.images.append(box.image)
            if box.memory:
                component.memory_limits[box.service] = box.memory
            for need in self._needs(box, boxes):
                if need not in component.depends_on:
                    component.depends_on.append(need)

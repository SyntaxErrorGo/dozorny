"""Zabbix: история метрик хоста из алерта и проблемы, которые загорелись рядом. Только чтение, через API.

Проверено на Zabbix 7.0. В версиях до 6.4 токен передаётся в теле запроса, это учтено, но вживую не проверялось.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

from ...core.models import Alert, Evidence
from ...core.sysmap import HOSTS, ZABBIX_HOST_KIND, Component, SystemMap
from ...reduce import logs
from ...reduce.series import summarize

NUMERIC = {"0", "3"}  # дробные и целые. Остальные типы значений это текст и логи
SEVERITIES = ["not_classified", "information", "warning", "average", "high", "disaster"]


class ZabbixConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["zabbix"]
    url: str  # адрес веб-интерфейса Zabbix, API лежит там же
    token_env: str = "ZABBIX_TOKEN"  # имя переменной окружения с токеном API
    host: str = "$host"  # техническое имя хоста, берётся из метки алерта
    # Метрики триггера из алерта берутся всегда. Здесь перечисляются ключи остальных метрик хоста,
    # которые стоит показать рядом, можно со звёздочкой: "system.cpu.util*", "vm.memory.*"
    items: list[str] = []
    max_items: int = Field(default=15, gt=0)
    max_points: int = Field(default=2000, gt=0)
    max_problems: int = Field(default=20, gt=0)
    timeout_s: float = Field(default=15, gt=0)


class ZabbixError(Exception):
    pass


def _clock(value: Any) -> datetime:
    return datetime.fromtimestamp(int(value), UTC)


def _severity(value: Any) -> str:
    try:
        return SEVERITIES[int(value)]
    except (ValueError, IndexError):
        return str(value)


class ZabbixCollector:
    name = "zabbix"
    config_model = ZabbixConfig

    def __init__(self, cfg: ZabbixConfig, transport: httpx.AsyncBaseTransport | None = None):
        self.cfg = cfg
        self.url = cfg.url.rstrip("/") + "/api_jsonrpc.php"
        self._transport = transport  # подменяется в тестах
        self._header_auth: bool | None = None  # узнаём у самого Zabbix при первом обращении

    async def _call(self, client: httpx.AsyncClient, method: str, params: Any, auth: bool = True) -> Any:
        body: dict[str, Any] = {"jsonrpc": "2.0", "method": method, "params": params, "id": 1}
        headers = {"Content-Type": "application/json-rpc"}
        if auth:
            token = os.environ.get(self.cfg.token_env, "")
            if not token:
                raise ZabbixError(f"не задан токен API: переменная окружения {self.cfg.token_env} пуста")
            if self._header_auth:
                headers["Authorization"] = f"Bearer {token}"
            else:
                body["auth"] = token
        r = await client.post(self.url, json=body, headers=headers)
        r.raise_for_status()
        answer = r.json()
        if "error" in answer:
            error = answer["error"]
            raise ZabbixError(f"{method}: {error.get('data') or error.get('message') or error}")
        return answer["result"]

    async def _detect_auth(self, client: httpx.AsyncClient) -> None:
        if self._header_auth is not None:
            return
        version = str(await self._call(client, "apiinfo.version", [], auth=False))
        try:
            major, minor = (int(part) for part in version.split(".")[:2])
        except ValueError:
            major, minor = 7, 0
        # С 6.4 токен передаётся заголовком, а поле auth в новых версиях убрано совсем.
        self._header_auth = (major, minor) >= (6, 4)

    async def collect(self, alert: Alert, start: datetime, end: datetime) -> list[Evidence]:
        # Без имени хоста в Zabbix искать нечего: алерт пришёл из другой системы.
        if alert.missing_labels(self.cfg.host):
            return []
        host_name = alert.render(self.cfg.host)
        async with httpx.AsyncClient(timeout=self.cfg.timeout_s, transport=self._transport) as client:
            await self._detect_auth(client)
            hosts = await self._call(
                client, "host.get", {"output": ["hostid", "host", "name"], "filter": {"host": [host_name]}}
            )
            if not hosts:
                text = f"хост {host_name} в Zabbix не найден или у учётки dozorny нет на него прав"
                return [Evidence(self.name, "Zabbix", text, ok=False)]
            host = hosts[0]
            trigger = await self._trigger(client, alert.labels.get("trigger_id"))
            mine = list(trigger.get("items") or []) if trigger else []
            others = await self._host_items(client, host["hostid"], {i["itemid"] for i in mine})

            lines = [f"Хост {host['host']} ({host['name']})."]
            if trigger:
                lines.append(f"Триггер из алерта: {trigger['description']}")
                lines.append(f"  условие срабатывания: {trigger['expression']}")
                if trigger.get("comments"):
                    lines.append(f"  описание от того, кто его настроил: {trigger['comments'].strip()[:400]}")
            for title, items in (("Метрики триггера из алерта:", mine), ("Другие метрики хоста:", others)):
                if items:
                    lines.append(title)
                    for item in items:
                        lines.append("  " + await self._describe(client, item, start, end))
            problems, count = await self._problems(client, host["hostid"], alert.labels.get("event_id"), start, end)

        metrics = Evidence(
            self.name,
            "Zabbix: метрики хоста за окно (время в UTC)",
            "\n".join(lines),
            {"items": len(mine) + len(others)},
        )
        return [metrics, Evidence(self.name, "Zabbix: проблемы рядом (время в UTC)", problems, {"problems": count})]

    async def discover(self, system_map: SystemMap) -> None:
        """Хосты Zabbix на карте: что это за машина, доступна ли она и какие на ней сейчас проблемы."""
        if not system_map.auto:
            return
        async with httpx.AsyncClient(timeout=self.cfg.timeout_s, transport=self._transport) as client:
            await self._detect_auth(client)
            hosts = await self._call(
                client,
                "host.get",
                {
                    "output": ["hostid", "host", "name"],
                    "selectInterfaces": ["available"],
                    "selectTags": ["tag", "value"],
                    "filter": {"status": "0"},  # только те, за которыми Zabbix сейчас следит
                },
            )
            triggers = await self._call(
                client,
                "trigger.get",
                {
                    "output": ["description", "priority"],
                    "selectHosts": ["hostid"],
                    "filter": {"value": 1},
                    "monitored": True,
                    "skipDependent": True,
                    "sortfield": "priority",
                    "sortorder": "DESC",
                },
            )
        problems: dict[str, list[str]] = {}
        for trigger in triggers:
            for host in trigger.get("hosts") or []:
                problems.setdefault(str(host.get("hostid")), []).append(str(trigger.get("description")))
        for host in hosts:
            name = str(host.get("host"))
            facts = []
            if host.get("name") and host["name"] != name:
                facts.append(str(host["name"]))
            facts += [f"{t['tag']}: {t['value']}" for t in host.get("tags") or [] if t.get("tag") and t.get("value")][
                :3
            ]
            mine = problems.get(str(host.get("hostid")), [])
            if mine:
                facts.append(f"проблем сейчас {len(mine)}: " + "; ".join(mine[:2]))
            unreachable = any(str(i.get("available")) == "2" for i in host.get("interfaces") or [])
            known = system_map.component(HOSTS, name)
            if known is None:
                known = Component(HOSTS, name, ZABBIX_HOST_KIND)
                system_map.components.append(known)
                if HOSTS not in system_map.namespaces:
                    system_map.namespaces.append(HOSTS)
            known.facts += [f for f in facts if f not in known.facts]
            known.down = max(known.down, int(unreachable))

    async def _trigger(self, client: httpx.AsyncClient, trigger_id: str | None) -> dict[str, Any] | None:
        if not trigger_id:
            return None
        found = await self._call(
            client,
            "trigger.get",
            {
                "triggerids": [trigger_id],
                "output": ["triggerid", "description", "expression", "comments"],
                "expandExpression": True,
                "expandDescription": True,
                "expandComment": True,
                "selectItems": ["itemid", "name", "key_", "value_type", "units", "lastvalue", "lastclock"],
            },
        )
        return found[0] if found else None

    async def _host_items(self, client: httpx.AsyncClient, host_id: str, skip: set[str]) -> list[dict[str, Any]]:
        if not self.cfg.items:
            return []
        found = await self._call(
            client,
            "item.get",
            {
                "hostids": [host_id],
                "output": ["itemid", "name", "key_", "value_type", "units", "lastvalue", "lastclock"],
                "search": {"key_": self.cfg.items},
                "searchByAny": True,
                "searchWildcardsEnabled": True,
                "filter": {"status": 0},  # выключенные метрики не нужны
                "sortfield": "name",
                "limit": self.cfg.max_items + len(skip),
            },
        )
        # Метрика без единого значения ничего не расскажет: обычно это заготовка, из которой считаются другие.
        seen = [i for i in found if i["itemid"] not in skip and int(i.get("lastclock") or 0)]
        return seen[: self.cfg.max_items]

    async def _describe(self, client: httpx.AsyncClient, item: dict[str, Any], start: datetime, end: datetime) -> str:
        """Одна строка про метрику: имя, ключ и то, как она вела себя в окне."""
        units = f", {item['units']}" if item.get("units") else ""
        head = f"{item['name']}{units} [{item['key_']}]"
        history = await self._call(
            client,
            "history.get",
            {
                "history": int(item["value_type"]),
                "itemids": [item["itemid"]],
                "time_from": int(start.timestamp()),
                "time_till": int(end.timestamp()),
                "output": ["clock", "value"],
                "sortfield": "clock",
                "sortorder": "ASC",
                "limit": self.cfg.max_points,
            },
        )
        if not history:
            # Метрика, которую перестали получать, для разбора важнее той, у которой всё ровно.
            if int(item.get("lastclock") or 0):
                seen = _clock(item["lastclock"])
                return f"{head}: за окно значений нет, последнее {item['lastvalue']} было в {seen:%H:%M:%S}"
            return f"{head}: значений нет"
        if item["value_type"] in NUMERIC:
            points = [(float(h["clock"]), float(h["value"])) for h in history]
            return f"{head}: {summarize(points, start.timestamp(), end.timestamp())}"
        # Текстовые метрики и логи сворачиваются в шаблоны так же, как строки из хранилища логов.
        rows = [(_clock(h["clock"]), "", str(h["value"])) for h in history if str(h["value"]).strip()]
        top = logs.rank(logs.cluster(rows), start, end, top=5)
        folded = logs.render(top, start, end).splitlines()
        return f"{head}: {len(rows)} значений\n" + "\n".join("    " + line for line in folded)

    async def _problems(
        self, client: httpx.AsyncClient, host_id: str, event_id: str | None, start: datetime, end: datetime
    ) -> tuple[str, int]:
        """Что ещё загорелось в окне на любых хостах и что на этом хосте горело до него."""
        fields = ["eventid", "name", "clock", "severity", "r_eventid"]
        in_window = await self._call(
            client,
            "event.get",
            {
                "source": 0,
                "object": 0,
                "value": 1,  # только начало проблемы, восстановления не нужны
                "time_from": int(start.timestamp()),
                "time_till": int(end.timestamp()),
                "output": fields,
                "selectHosts": ["host"],
                "sortfield": ["clock"],
                "sortorder": "ASC",
                "limit": self.cfg.max_problems,
            },
        )
        older = await self._call(
            client,
            "problem.get",
            {
                "hostids": [host_id],
                "source": 0,
                "object": 0,
                "time_till": int(start.timestamp()) - 1,
                "output": ["eventid", "name", "clock", "severity"],
                "sortfield": ["eventid"],
                "sortorder": "DESC",
                "limit": self.cfg.max_problems,
            },
        )
        lines: list[str] = []
        if in_window:
            lines.append("Загорелись за окно:")
            for event in in_window:
                hosts = ", ".join(h["host"] for h in event.get("hosts") or []) or "хост неизвестен"
                marks = []
                if event_id and event["eventid"] == event_id:
                    marks.append("это разбираемый алерт")
                if str(event.get("r_eventid") or "0") != "0":
                    marks.append("уже погасла")
                suffix = f" ({'; '.join(marks)})" if marks else ""
                when, severity = _clock(event["clock"]), _severity(event["severity"])
                lines.append(f"  {when:%H:%M:%S} {severity} {hosts}: {event['name']}{suffix}")
        else:
            lines.append("За окно проблем в Zabbix не загоралось.")
        if older:
            lines.append("Горели на этом хосте ещё до окна и не погасли:")
            for problem in older:
                lines.append(
                    f"  с {_clock(problem['clock']):%Y-%m-%d %H:%M} {_severity(problem['severity'])}: {problem['name']}"
                )
        return "\n".join(lines), len(in_window) + len(older)

"""Настраивает Zabbix на стенде: хост shop, метрики, триггеры и отправку проблем в dozorny.

Запускается командой make zabbix. Можно запускать повторно: то, что уже создано, не дублируется.
В конце создаёт токен API для dozorny и пишет его в .env.zabbix рядом с docker-compose.yml.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

URL = os.environ.get("ZABBIX_URL", "http://zabbix-web:8080") + "/api_jsonrpc.php"
# Учётка, с которой Zabbix ставится из коробки. На стенде её никто не меняет.
ADMIN_USER = os.environ.get("ZABBIX_ADMIN_USER", "Admin")
ADMIN_PASSWORD = os.environ.get("ZABBIX_ADMIN_PASSWORD", "zabbix")
WEBHOOK_URL = os.environ.get("DOZORNY_WEBHOOK", "http://dozorny:8080/webhook/zabbix")
WEBHOOK_TOKEN = os.environ["DOZORNY_TOKEN"]
MEDIATYPE_FILE = Path(os.environ.get("MEDIATYPE_FILE", "/mediatype/mediatype-dozorny.yaml"))
OUT = Path(os.environ.get("TOKEN_OUT", "/stand/.env.zabbix"))

session = ""


def api(method: str, params: Any, auth: bool = True) -> Any:
    body = json.dumps({"jsonrpc": "2.0", "method": method, "params": params, "id": 1}).encode()
    headers = {"Content-Type": "application/json-rpc"}
    if auth:
        headers["Authorization"] = f"Bearer {session}"
    with urllib.request.urlopen(urllib.request.Request(URL, body, headers), timeout=30) as response:
        answer = json.load(response)
    if "error" in answer:
        raise RuntimeError(f"{method}: {answer['error'].get('data') or answer['error']}")
    return answer["result"]


def wait_for_zabbix() -> str:
    for _ in range(90):
        try:
            return str(api("apiinfo.version", [], auth=False))
        except (urllib.error.URLError, OSError, json.JSONDecodeError, RuntimeError):
            time.sleep(2)
    sys.exit("Zabbix не ответил за три минуты")


def one(method: str, query: dict[str, Any], id_field: str) -> str | None:
    found = api(method, {"output": [id_field], **query})
    return str(found[0][id_field]) if found else None


def ensure(kind: str, query: dict[str, Any], create: dict[str, Any], id_field: str) -> str:
    """Возвращает id существующего объекта или создаёт его."""
    existing = one(f"{kind}.get", query, id_field)
    if existing:
        return existing
    return str(api(f"{kind}.create", create)[id_field + "s"][0])


def prometheus_rate(pattern: str, default: str | None = None) -> list[dict[str, Any]]:
    """Шаги обработки: достать сумму счётчика из текста /metrics и превратить её в скорость в секунду."""
    pick: dict[str, Any] = {"type": 22, "params": f"{pattern}\nfunction\nsum", "error_handler": 0}
    if default is not None:
        # пока не было ни одной ошибки, такого счётчика в /metrics нет: считаем, что он равен нулю
        pick.update(error_handler=2, error_handler_params=default)
    return [pick, {"type": 10, "params": "", "error_handler": 0, "error_handler_params": ""}]


def main() -> None:
    global session
    version = wait_for_zabbix()
    session = api("user.login", {"username": ADMIN_USER, "password": ADMIN_PASSWORD}, auth=False)
    print(f"Zabbix {version} отвечает")

    group = ensure("hostgroup", {"filter": {"name": "Shop"}}, {"name": "Shop"}, "groupid")
    host = ensure(
        "host",
        {"filter": {"host": "shop"}},
        {
            "host": "shop",
            "name": "Сервис заказов shop",
            "groups": [{"groupid": group}],
            "tags": [{"tag": "service", "value": "shop"}],
        },
        "hostid",
    )

    def item(key: str, **fields: Any) -> str:
        return ensure(
            "item",
            {"hostids": host, "filter": {"key_": key}},
            {"hostid": host, "key_": key, "delay": "10s", "history": "7d", "trends": "0", **fields},
            "itemid",
        )

    # Zabbix сам забирает страницу /metrics у сервиса, как это делал бы Prometheus.
    master = item(
        "shop.metrics",
        name="Страница метрик сервиса shop",
        type=19,
        url="http://shop:8000/metrics",
        value_type=4,
        history="0",
        timeout="3s",
    )
    dependent = {"type": 18, "master_itemid": master, "value_type": 0, "delay": "0"}
    item(
        "shop.requests.rate",
        name="Запросов к shop в секунду",
        preprocessing=prometheus_rate('http_requests_total{path="/order"}'),
        **dependent,
    )
    item(
        "shop.errors.rate",
        name="Ошибок 5xx у shop в секунду",
        preprocessing=prometheus_rate('http_requests_total{path="/order",status=~"5.."}', default="0"),
        **dependent,
    )
    item(
        "shop.duration.rate",
        name="Секунд работы shop над запросами за секунду",
        preprocessing=prometheus_rate('http_request_duration_seconds_sum{path="/order"}'),
        **dependent,
    )
    # Среднее время ответа: сколько секунд ушло на запросы, делённое на число запросов.
    item(
        "shop.latency.avg",
        name="Среднее время ответа shop, секунды",
        type=15,
        params="last(//shop.duration.rate)/(last(//shop.requests.rate)+0.0001)",
        value_type=0,
    )
    # Сколько секунд Zabbix ждёт, пока база и сервис примут соединение. Ноль значит, что соединиться не удалось.
    item("net.tcp.service.perf[tcp,db,5432]", name="Время установки соединения с базой db, секунды", type=3, value_type=0)
    item(
        "net.tcp.service.perf[tcp,shop,8000]",
        name="Время установки соединения с сервисом shop, секунды",
        type=3,
        value_type=0,
    )
    item("net.tcp.service[tcp,db,5432]", name="База db отвечает по сети (1 да, 0 нет)", type=3, value_type=3)
    item("net.tcp.service[tcp,shop,8000]", name="Сервис shop отвечает по сети (1 да, 0 нет)", type=3, value_type=3)

    def trigger(name: str, expression: str, priority: int, comments: str) -> None:
        ensure(
            "trigger",
            {"hostids": host, "filter": {"description": name}},
            {"description": name, "expression": expression, "priority": priority, "comments": comments},
            "triggerid",
        )

    trigger(
        "Сервис shop отвечает ошибками",
        "avg(/shop/shop.errors.rate,1m)/(avg(/shop/shop.requests.rate,1m)+0.001)>0.2",
        4,
        "Больше 20% запросов к shop заканчиваются ошибкой 5xx.",
    )
    trigger(
        "Сервис shop отвечает медленно",
        "avg(/shop/shop.latency.avg,1m)>1",
        3,
        "Запросы к shop в среднем выполняются дольше секунды.",
    )
    trigger(
        "База db недоступна по сети",
        "max(/shop/net.tcp.service[tcp,db,5432],30s)=0",
        4,
        "Zabbix не может открыть соединение с базой db на порту 5432.",
    )
    trigger(
        "Сервис shop недоступен по сети",
        "max(/shop/net.tcp.service[tcp,shop,8000],30s)=0",
        5,
        "Zabbix не может открыть соединение с сервисом shop на порту 8000.",
    )

    # Способ оповещения берётся из того же файла, который получает пользователь: так он проверяется на деле.
    api(
        "configuration.import",
        {
            "format": "yaml",
            "source": MEDIATYPE_FILE.read_text(encoding="utf-8"),
            "rules": {"mediaTypes": {"createMissing": True, "updateExisting": True}},
        },
    )
    media = api("mediatype.get", {"filter": {"name": "dozorny"}, "output": ["mediatypeid", "parameters"]})
    mediatype = str(media[0]["mediatypeid"])
    own = {"url": WEBHOOK_URL, "token": WEBHOOK_TOKEN}
    parameters = [{"name": p["name"], "value": own.get(p["name"], p["value"])} for p in media[0]["parameters"]]
    api("mediatype.update", {"mediatypeid": mediatype, "parameters": parameters})

    # Учётка dozorny: только чтение группы Shop. От её имени читаются данные, ей же приходят оповещения.
    usergroup = ensure(
        "usergroup",
        {"filter": {"name": "dozorny"}},
        {"name": "dozorny", "hostgroup_rights": [{"id": group, "permission": 2}]},
        "usrgrpid",
    )
    role = one("role.get", {"filter": {"name": "User role"}}, "roleid")
    user = ensure(
        "user",
        {"filter": {"username": "dozorny"}},
        {
            "username": "dozorny",
            "passwd": os.urandom(18).hex() + "Aa1!",  # под этой учёткой никто не входит, нужен только токен
            "roleid": role,
            "usrgrps": [{"usrgrpid": usergroup}],
            "medias": [{"mediatypeid": mediatype, "sendto": "dozorny", "active": 0, "severity": 63}],
        },
        "userid",
    )
    ensure(
        "action",
        {"filter": {"name": "Проблемы в dozorny", "eventsource": 0}},
        {
            "name": "Проблемы в dozorny",
            "eventsource": 0,
            "esc_period": "1h",
            "operations": [
                {
                    "operationtype": 0,
                    "opmessage": {"default_msg": 1, "mediatypeid": mediatype},
                    "opmessage_usr": [{"userid": user}],
                }
            ],
        },
        "actionid",
    )

    for old in api("token.get", {"output": ["tokenid"], "filter": {"name": "dozorny"}, "userids": user}):
        api("token.delete", [old["tokenid"]])
    token_id = api("token.create", {"name": "dozorny", "userid": user})["tokenids"][0]
    token = api("token.generate", [token_id])[0]["token"]
    OUT.write_text(f"ZABBIX_TOKEN={token}\n", encoding="utf-8")
    print(f"готово: хост shop, 9 метрик, 4 триггера, оповещения в dozorny, токен записан в {OUT.name}")


if __name__ == "__main__":
    main()

"""Zabbix: приём проблем и источник данных.

Ответы API в tests/fixtures/zabbix записаны с настоящего Zabbix 7.0.33 на стенде в момент,
когда там была остановлена база. Тело вебхука тоже взято из Zabbix как есть.
"""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from conftest import make_worker
from fastapi.testclient import TestClient

from dozorny.adapters.collect.zabbix import ZabbixCollector, ZabbixConfig, ZabbixError
from dozorny.adapters.intake.zabbix import ZabbixIntake
from dozorny.adapters.store.sqlite import SQLiteStore
from dozorny.api.app import create_app
from dozorny.core.models import Alert
from dozorny.wiring import Deps

DATA = Path(__file__).parent / "fixtures" / "zabbix"
START = datetime.fromtimestamp(1798046122, UTC)  # 17:15:22, за три минуты до проблемы
END = datetime.fromtimestamp(1798046370, UTC)  # 17:19:30
NOW = datetime(2026, 12, 23, 17, 18, 23, tzinfo=UTC)

# Так Zabbix 7.0 заполнил параметры способа оповещения. Макрос EVENT.TIMESTAMP он не знает и прислал как есть.
PAYLOAD = {
    "event_id": "26",
    "event_value": "1",
    "event_name": "Сервис shop отвечает ошибками",
    "timestamp": "{EVENT.TIMESTAMP}",
    "severity": "4",
    "trigger_id": "25228",
    "trigger_name": "Сервис shop отвечает ошибками",
    "host": "shop",
    "host_name": "Сервис заказов shop",
    "host_id": "10683",
    "tags": '[{"tag":"service","value":"shop"}]',
    "opdata": "3.500418027971862, 3.500418027971862",
}


def parse(**changes):
    (alert,) = ZabbixIntake(clock=lambda: NOW).parse({**PAYLOAD, **changes})
    return alert


# --- приём ---


def test_problem_becomes_an_alert_with_labels_for_queries_and_playbooks():
    alert = parse()
    assert alert.name == "Сервис shop отвечает ошибками" and alert.status == "firing"
    assert alert.labels == {
        "alertname": "Сервис shop отвечает ошибками",
        "source": "zabbix",
        "host": "shop",
        "host_id": "10683",
        "trigger_id": "25228",
        "event_id": "26",
        "severity": "high",
        "service": "shop",  # тег хоста стал меткой: по нему ищутся логи и подбирается плейбук
    }
    assert alert.annotations["summary"] == "Сервис shop отвечает ошибками"
    assert alert.fingerprint == "zabbix:25228:shop"


def test_recovery_is_not_a_new_problem():
    assert parse(event_value="0").status == "resolved"


def test_same_trigger_firing_again_keeps_its_fingerprint():
    assert parse(event_id="99").fingerprint == parse().fingerprint
    assert parse(trigger_id="1").fingerprint != parse().fingerprint


def test_start_time_comes_from_the_timestamp_when_zabbix_knows_that_macro():
    assert parse(timestamp="1798046302").starts_at == datetime(2026, 12, 23, 17, 18, 22, tzinfo=UTC)


@pytest.mark.parametrize(
    ("age", "seconds"),
    [("0s", 0), ("45s", 45), ("3m 10s", 190), ("2h 5m 1s", 7501), ("1d 2h 5m", 93900)],
)
def test_start_time_falls_back_to_the_event_age_on_older_zabbix(age, seconds):
    assert parse(age=age).starts_at == NOW - timedelta(seconds=seconds)


def test_without_any_time_the_alert_starts_now():
    assert parse().starts_at == NOW
    assert parse(age="{EVENT.AGE}").starts_at == NOW


def test_tags_cannot_replace_the_labels_we_search_by():
    alert = parse(tags='[{"tag":"host","value":"evil"},{"tag":"prod"},{"tag":"team","value":"shop"}]')
    assert alert.labels["host"] == "shop"
    assert alert.labels["prod"] == "true" and alert.labels["team"] == "shop"


def test_broken_tags_and_missing_fields_do_not_break_the_intake():
    (alert,) = ZabbixIntake(clock=lambda: NOW).parse({"event_name": "Диск заполнен", "tags": "{не json"})
    assert alert.name == "Диск заполнен" and alert.status == "firing"
    assert alert.labels == {"alertname": "Диск заполнен", "source": "zabbix"}


def test_webhook_route_accepts_a_zabbix_problem():
    worker = make_worker(SQLiteStore(":memory:"))
    app = create_app(Deps(intakes={"zabbix": ZabbixIntake()}, worker=worker, token="s3cret"))
    with TestClient(app) as client:
        auth = {"Authorization": "Bearer s3cret"}
        assert client.post("/webhook/zabbix", json=PAYLOAD, headers=auth).json() == {"accepted": 1}
        assert client.post("/webhook/zabbix", json={**PAYLOAD, "event_id": "27"}, headers=auth).json() == {
            "accepted": 0  # тот же триггер загорелся снова раньше, чем прошла пауза
        }
        assert client.post("/webhook/zabbix", json=PAYLOAD).status_code == 401


# --- источник ---


def recorded(method: str, params) -> dict:
    name = method
    if method == "history.get":
        name = f"history.get.{params['itemids'][0]}"
    return json.loads((DATA / f"{name}.json").read_text(encoding="utf-8"))


def zabbix(calls, answers=recorded, **overrides):
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        calls.append((body["method"], body, request.headers.get("authorization")))
        return httpx.Response(200, json=answers(body["method"], body["params"]))

    cfg = ZabbixConfig(type="zabbix", url="http://zabbix:8080/", items=["shop.*", "net.tcp.service*"], **overrides)
    return ZabbixCollector(cfg, transport=httpx.MockTransport(handler))


def alert(**labels):
    return Alert("A", "firing", {"alertname": "A", **labels}, {}, END, "f")


FROM_ZABBIX = {"host": "shop", "trigger_id": "25228", "event_id": "26"}


@pytest.fixture(autouse=True)
def token(monkeypatch):
    monkeypatch.setenv("ZABBIX_TOKEN", "t0ken")


def test_collects_trigger_metrics_host_metrics_and_nearby_problems():
    calls: list = []
    metrics, problems = asyncio.run(zabbix(calls).collect(alert(**FROM_ZABBIX), START, END))

    assert metrics.source == "zabbix" and metrics.ok and metrics.stats == {"items": 4}
    text = metrics.text
    assert text.startswith("Хост shop (Сервис заказов shop).\nТриггер из алерта: Сервис shop отвечает ошибками\n")
    assert "условие срабатывания: avg(/shop/shop.errors.rate,1m)/(avg(/shop/shop.requests.rate,1m)+0.001)>0.2" in text
    assert "описание от того, кто его настроил: Больше 20% запросов к shop заканчиваются ошибкой 5xx." in text
    # метрики самого триггера идут первыми и в «другие» второй раз не попадают
    mine, others = text.split("Другие метрики хоста:")
    assert "Ошибок 5xx у shop в секунду [shop.errors.rate]: в начале 0, минимум 0, максимум" in mine
    assert "shop.errors.rate" not in others
    # вот строка, по которой видно причину: база перестала отвечать за 17 секунд до алерта
    assert "База db отвечает по сети (1 да, 0 нет) [net.tcp.service[tcp,db,5432]]: в начале 1, минимум 0" in others
    assert "самое резкое изменение: с 1 до 0 в 17:18:05" in others
    assert "Сервис shop отвечает по сети (1 да, 0 нет) [net.tcp.service[tcp,shop,8000]]: всё время ровно 1" in others
    # заготовка, из которой считаются другие метрики, своих значений не хранит и в разбор не идёт
    assert "shop.metrics" not in text

    assert problems.stats == {"problems": 2}
    assert problems.text.splitlines() == [
        "Загорелись за окно:",
        "  17:18:22 high shop: Сервис shop отвечает ошибками (это разбираемый алерт)",
        "  17:18:25 high shop: База db недоступна по сети",
    ]


def test_asks_zabbix_only_for_the_window_and_only_reads():
    calls: list = []
    asyncio.run(zabbix(calls).collect(alert(**FROM_ZABBIX), START, END))
    methods = [m for m, _, _ in calls]
    assert methods[:4] == ["apiinfo.version", "host.get", "trigger.get", "item.get"]
    assert all(m.endswith((".get", ".version")) for m in methods), "источник не должен ничего менять"
    history = [body["params"] for m, body, _ in calls if m == "history.get"]
    assert len(history) == 4
    assert {(h["time_from"], h["time_till"]) for h in history} == {(1798046122, 1798046370)}
    # у целых и дробных значений в Zabbix разные таблицы истории
    assert {h["history"] for h in history} == {0, 3}


def test_new_zabbix_gets_the_token_in_a_header_and_never_in_the_body():
    calls: list = []
    asyncio.run(zabbix(calls).collect(alert(**FROM_ZABBIX), START, END))
    assert calls[0][2] is None, "версию спрашиваем без токена"
    assert all(header == "Bearer t0ken" and "auth" not in body for _, body, header in calls[1:])


def test_old_zabbix_gets_the_token_in_the_body():
    def answers(method, params):
        return (
            {"jsonrpc": "2.0", "result": "6.0.30", "id": 1} if method == "apiinfo.version" else recorded(method, params)
        )

    calls: list = []
    asyncio.run(zabbix(calls, answers).collect(alert(**FROM_ZABBIX), START, END))
    assert all(header is None and body["auth"] == "t0ken" for _, body, header in calls[1:])


def test_alert_without_a_host_is_not_ours():
    calls: list = []
    assert asyncio.run(zabbix(calls).collect(alert(job="shop"), START, END)) == []
    assert calls == []


def test_alert_from_another_system_gets_host_metrics_without_a_trigger():
    calls: list = []
    metrics, _ = asyncio.run(zabbix(calls, host="$instance").collect(alert(instance="shop"), START, END))
    assert "trigger.get" not in [m for m, _, _ in calls]
    assert "Триггер из алерта" not in metrics.text and "Метрики триггера" not in metrics.text
    assert metrics.stats == {"items": 4} and "shop.errors.rate" in metrics.text


def test_unknown_host_is_reported_instead_of_silence():
    def answers(method, params):
        return {"jsonrpc": "2.0", "result": [], "id": 1} if method == "host.get" else recorded(method, params)

    (ev,) = asyncio.run(zabbix([], answers).collect(alert(host="ghost"), START, END))
    assert not ev.ok and "хост ghost в Zabbix не найден" in ev.text


def test_missing_token_is_a_clear_error(monkeypatch):
    monkeypatch.delenv("ZABBIX_TOKEN")
    with pytest.raises(ZabbixError, match="ZABBIX_TOKEN"):
        asyncio.run(zabbix([]).collect(alert(**FROM_ZABBIX), START, END))


def test_api_error_text_reaches_the_report():
    def answers(method, params):
        if method == "host.get":
            return {
                "jsonrpc": "2.0",
                "error": {"code": -32602, "message": "Invalid params.", "data": "Not authorized."},
            }
        return recorded(method, params)

    with pytest.raises(ZabbixError, match=r"host\.get: Not authorized\."):
        asyncio.run(zabbix([], answers).collect(alert(**FROM_ZABBIX), START, END))


def test_text_items_are_folded_into_templates_and_silent_items_say_so():
    items = [
        {"itemid": "1", "name": "Лог приложения", "key_": "log[/var/log/app.log]", "value_type": "2", "units": ""},
        {"itemid": "2", "name": "Свободно на диске", "key_": "vfs.fs.size[/,pfree]", "value_type": "0", "units": "%"},
    ]
    for item in items:
        item.update(lastvalue="7", lastclock="1798040000")
    lines = [{"clock": str(1798046200 + i), "value": f"ERROR: payment {i} failed: timeout"} for i in range(6)]

    def answers(method, params):
        if method == "item.get":
            return {"jsonrpc": "2.0", "result": items, "id": 1}
        if method == "history.get":
            return {"jsonrpc": "2.0", "result": lines if params["itemids"] == ["1"] else [], "id": 1}
        return recorded(method, params)

    metrics, _ = asyncio.run(zabbix([], answers).collect(alert(host="shop"), START, END))
    assert "Лог приложения [log[/var/log/app.log]]: 6 значений\n    x6  17:16:40..17:16:45  [ОШИБКА" in metrics.text
    assert "ERROR: payment 0 failed: timeout" in metrics.text
    assert (
        "Свободно на диске, % [vfs.fs.size[/,pfree]]: за окно значений нет, последнее 7 было в 15:33:20" in metrics.text
    )

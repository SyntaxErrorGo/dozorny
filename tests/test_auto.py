"""Лёгкая установка: Loki, автоподбор запросов в Prometheus, опрос алертов и запуск без файла конфига."""

import asyncio
import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from conftest import make_worker

from dozorny import config, wiring
from dozorny.adapters.collect.loki import LokiCollector, LokiConfig
from dozorny.adapters.collect.opensearch import OpenSearchCollector, OpenSearchConfig
from dozorny.adapters.collect.prometheus import PrometheusCollector, PrometheusConfig, split_ratio, split_threshold
from dozorny.adapters.intake.prometheus_poll import PrometheusAlerts
from dozorny.adapters.store.sqlite import SQLiteStore
from dozorny.core.discovery import discover
from dozorny.core.models import Alert
from dozorny.core.poller import poll_once

START = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
END = START + timedelta(minutes=5)
RULE = (
    'sum(rate(http_requests_total{job="shop",status=~"5.."}[1m]))'
    ' / sum(rate(http_requests_total{job="shop"}[1m])) > 0.2'
)
RULES = {
    "status": "success",
    "data": {
        "groups": [
            {
                "rules": [
                    {
                        "name": "ShopHighErrorRate",
                        "query": RULE,
                        "labels": {"severity": "critical"},
                        "annotations": {"summary": "Много ошибок"},
                        "type": "alerting",
                    },
                    {"name": "ShopDown", "query": 'up{job="shop"} == 0', "labels": {}, "annotations": {}},
                ]
            }
        ]
    },
}
TARGETS = {
    "status": "success",
    "data": {
        "activeTargets": [
            {"labels": {"job": "shop", "instance": "shop:8000"}, "health": "up"},
            {"labels": {"job": "shop", "instance": "shop2:8000"}, "health": "down"},
            {"labels": {"job": "prometheus", "instance": "localhost:9090"}, "health": "up"},
        ]
    },
}


def alert(name="ShopHighErrorRate", **labels):
    return Alert(name, "firing", {"alertname": name, **labels}, {}, END, "f")


# --- правило алерта разбирается на величину и порог ---


def test_threshold_is_cut_off_the_alert_rule_so_the_value_itself_can_be_asked():
    value, condition = split_threshold(RULE)
    assert condition == "> 0.2" and value.endswith("[1m]))") and ">" not in value.split("}")[-1]
    assert split_threshold('up{job="shop"} == 0') == ('up{job="shop"}', "== 0")
    # сравнение внутри отбора меток и сравнение двух выражений порогом не считаются
    assert split_threshold('errors{code!="200"}') == ('errors{code!="200"}', "")
    assert split_threshold("a > b") == ("a > b", "")
    assert split_threshold("histogram_quantile(0.95, sum by (le) (rate(x[1m]))) > bool 1.5")[1] == "> 1.5"


def test_ratio_is_split_into_its_two_parts_and_nothing_else_is():
    value, _ = split_threshold(RULE)
    top, bottom = split_ratio(value)
    assert 'status=~"5.."' in top and "status" not in bottom
    assert split_ratio("rate(x[1m]) / 1024") == []  # деление на число это пересчёт единиц
    assert split_ratio("a / on(job) b") == [] and split_ratio("sum(a / b)") == [] and split_ratio("a") == []


# --- Prometheus сам подбирает запросы ---


def prometheus(seen, **cfg):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/rules":
            return httpx.Response(200, json=RULES)
        if request.url.path == "/api/v1/targets":
            return httpx.Response(200, json=TARGETS)
        if request.url.path == "/api/v1/query":
            return httpx.Response(200, json={"data": {"result": []}})  # сборщиков баз и серверов здесь нет
        query = request.url.params["query"]
        seen.append(query)
        if "process_" in query:
            return httpx.Response(200, json={"status": "success", "data": {"result": []}})
        values = [[START.timestamp() + i * 15, "0"] for i in range(10)] + [[START.timestamp() + 150, "0.9"]]
        series = [{"metric": {"job": "shop"}, "values": values}, {"metric": {"job": "other"}, "values": values}]
        return httpx.Response(200, json={"status": "success", "data": {"resultType": "matrix", "result": series}})

    return PrometheusCollector(
        PrometheusConfig(type="prometheus", url="http://prom:9090", **cfg), transport=httpx.MockTransport(handler)
    )


def test_prometheus_without_queries_asks_what_the_alert_rule_measures():
    seen: list[str] = []
    collector = prometheus(seen)
    (ev,) = asyncio.run(collector.collect(alert(job="shop"), START, END))
    # величина из правила без порога, обе части деления и известные метрики сервиса
    assert seen[0].startswith("sum(rate(http_requests_total") and "> 0.2" not in seen[0]
    assert seen[1].endswith('status=~"5.."}[1m]))') and seen[2] == 'sum(rate(http_requests_total{job="shop"}[1m]))'
    assert 'up{job="shop"}' in seen
    assert "Величина из правила алерта (алерт срабатывает при > 0.2) (job=shop)" in ev.text
    assert "job=other" not in ev.text.split("Сервис отвечает")[0]  # чужие ряды из правила отброшены
    assert "Память процесса" not in ev.text  # метрики у сервиса нет: молчим, а не пишем «нет данных»

    asyncio.run(collector.collect(alert(job="shop"), START, END))
    assert len(seen) == 12  # правила спрошены один раз, второй разбор взял их из памяти


def test_prometheus_with_own_queries_stays_exactly_as_configured():
    seen: list[str] = []
    collector = prometheus(seen, queries=[{"name": "Ошибки", "expr": 'rate(errors{job="$job"}[1m])'}])
    asyncio.run(collector.collect(alert(job="shop"), START, END))
    assert seen == ['rate(errors{job="shop"}[1m])']


def test_unknown_alert_still_gets_the_common_metrics_of_its_service():
    seen: list[str] = []
    (ev,) = asyncio.run(prometheus(seen).collect(alert("Custom", job="shop"), START, END))
    assert seen[0] == 'up{job="shop"}' and "Сервис отвечает Prometheus" in ev.text
    assert asyncio.run(prometheus([]).collect(alert("Custom"), START, END)) == []  # спросить не о чем


def test_map_is_built_from_what_prometheus_scrapes_when_there_is_no_kubernetes():
    system_map = asyncio.run(discover([prometheus([])], [], START, auto=True))
    shop = system_map.component("", "shop")
    assert shop and (shop.replicas, shop.down, shop.kind) == (2, 1, "job в Prometheus")
    assert {a.name for a in system_map.alerts} == {"ShopHighErrorRate", "ShopDown"}
    text = system_map.describe("")
    assert "мониторингу не отвечает 1 из 2" in text and "ShopDown" in text
    assert "Сервисы, которые опрашивает мониторинг" in text
    # карта переживает сохранение в базу, и алерт без namespace получает её как справку для модели
    store = SQLiteStore(":memory:")
    store.save_map(system_map.to_json(), START)
    assert "shop" in make_worker(store)._system_context(alert(job="shop"))


# --- Loki ---

LOKI_LINES = [
    json.dumps({"level": "ERROR", "message": f"order {n} failed: OperationalError: connection refused"})
    for n in range(40)
] + ["plain text line without json"]


def loki(seen, **cfg):
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.path, dict(request.url.params), dict(request.headers)))
        path = request.url.path
        if path.endswith("/values"):
            label = path.split("/")[-2]
            values = {"service_name": ["shop", "db"], "pod": ["worker-7d9f8-x2k"]}.get(label, [])
            return httpx.Response(200, json={"status": "success", "data": values})
        if path.endswith("/query"):
            return httpx.Response(200, json={"data": {"result": [{"value": [0, "5000"]}]}})
        base = int((START + timedelta(minutes=4)).timestamp()) * 10**9
        values = [[str(base + i * 10**9), line] for i, line in enumerate(LOKI_LINES)]
        return httpx.Response(200, json={"data": {"result": [{"stream": {"service_name": "shop"}, "values": values}]}})

    return LokiCollector(LokiConfig(type="loki", url="http://loki:3100", **cfg), transport=httpx.MockTransport(handler))


def test_loki_finds_the_stream_of_the_service_by_itself_and_folds_its_lines():
    seen: list = []
    collector = loki(seen)
    (ev,) = asyncio.run(collector.collect(alert(job="shop"), START, END))
    ranges = [params for path, params, _ in seen if path.endswith("query_range")]
    assert ranges[0]["query"] == '{service_name="shop"}' and ranges[0]["direction"] == "backward"
    assert ev.stats == {"lines": 41, "templates": 2}
    assert "Всего строк за окно: 5000, разобрано последних 41" in ev.text
    assert "x40" in ev.text and "OperationalError: connection refused" in ev.text and "ОШИБКА" in ev.text

    before = len(seen)
    asyncio.run(collector.collect(alert(job="shop"), START, END))
    assert not [p for p, _, _ in seen[before:] if p.endswith("/values")]  # список потоков взят из памяти


def test_loki_matches_a_deployment_to_its_pods_and_says_so_when_nothing_is_found():
    seen: list = []
    asyncio.run(loki(seen).collect(alert(deployment="worker"), START, END))
    assert [p["query"] for path, p, _ in seen if path.endswith("query_range")] == ['{pod=~"worker-.+"}']

    (ev,) = asyncio.run(loki([]).collect(alert(job="billing"), START, END))
    assert "не найдены" in ev.text and "billing" in ev.text and ev.stats["lines"] == 0
    (ev,) = asyncio.run(loki([]).collect(alert(), START, END))
    assert "нет меток с именем сервиса" in ev.text


def test_loki_with_an_explicit_query_follows_the_label_rule_and_sends_the_tenant():
    seen: list = []
    collector = loki(seen, query='{namespace="$namespace", pod="$pod"}', tenant="team-a")
    assert asyncio.run(collector.collect(alert(job="shop"), START, END)) == []  # меток нет: источник пропущен
    asyncio.run(collector.collect(alert(namespace="prod", pod="shop-1"), START, END))
    _, params, headers = next(s for s in seen if s[0].endswith("query_range"))
    assert params["query"] == '{namespace="prod", pod="shop-1"}' and headers["x-scope-orgid"] == "team-a"


def test_opensearch_can_pick_the_lines_of_the_service_by_itself():
    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"hits": {"total": {"value": 0}, "hits": []}})

    cfg = OpenSearchConfig(type="opensearch", url="http://os:9200", filter="auto")
    collector = OpenSearchCollector(cfg, transport=httpx.MockTransport(handler))
    asyncio.run(collector.collect(alert(job="shop", instance="shop:8000"), START, END))
    asyncio.run(collector.collect(alert(), START, END))
    queries = [b["query"]["bool"]["filter"][1]["query_string"]["query"] for b in bodies]
    assert queries == ['"shop"', "*"]


# --- алерты без вебхука ---

FIRING = {
    "status": "success",
    "data": {
        "alerts": [
            {
                "labels": {"alertname": "ShopHighErrorRate", "job": "shop", "severity": "critical"},
                "annotations": {"summary": "Много ошибок"},
                "state": "firing",
                "activeAt": "2026-01-01T12:04:00Z",
            },
            {"labels": {"alertname": "Pending", "job": "shop"}, "state": "pending", "activeAt": "2026-01-01T12:04:30Z"},
        ]
    },
}


class Feed:
    name = "fake"

    def __init__(self, payload):
        self.payload = payload

    async def firing(self):
        feed = PrometheusAlerts(
            "http://prom:9090", transport=httpx.MockTransport(lambda r: httpx.Response(200, json=self.payload))
        )
        return await feed.firing()


def test_alerts_are_taken_from_prometheus_once_while_they_keep_firing():
    store = SQLiteStore(":memory:")
    worker = make_worker(store)
    feed = Feed(FIRING)
    (one,) = asyncio.run(feed.firing())  # ожидающий алерт не берём: он ещё может не сработать
    assert one.name == "ShopHighErrorRate" and one.fingerprint.startswith("prom:")
    assert one.starts_at == datetime(2026, 1, 1, 12, 4, tzinfo=UTC) and one.annotations == {"summary": "Много ошибок"}

    assert asyncio.run(poll_once(feed, worker)) == 1
    assert asyncio.run(poll_once(feed, worker)) == 0  # алерт всё ещё горит, второй раз не берём
    asyncio.run(worker.run_once())
    assert asyncio.run(poll_once(feed, worker)) == 0 and len(store.recent(10)) == 1

    # тот же алерт, но отклонённый из-за недавнего такого же, не предлагается на каждом опросе заново
    later = json.loads(json.dumps(FIRING))
    later["data"]["alerts"][0]["activeAt"] = (datetime.now(UTC) + timedelta(minutes=1)).isoformat()
    offered: set = set()
    submitted: list[str] = []
    real = worker.submit
    worker.submit = lambda a: submitted.append(a.name) or real(a)
    for _ in range(3):
        assert asyncio.run(poll_once(Feed(later), worker, offered)) == 0  # отклонён: такой же только что разбирали
    assert submitted == ["ShopHighErrorRate"] and len(offered) == 1
    assert asyncio.run(poll_once(Feed({"data": {"alerts": []}}), worker, offered)) == 0 and offered == set()
    worker.submit = real

    # погас и загорелся снова позже: это новый случай
    again = json.loads(json.dumps(FIRING))
    again["data"]["alerts"][0]["activeAt"] = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    worker.cooldown = timedelta(0)
    assert asyncio.run(poll_once(Feed(again), worker)) == 1


# --- запуск без файла конфига ---


def test_one_address_is_enough_to_start(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DOZORNY_TOKEN", raising=False)
    monkeypatch.delenv("DOZORNY_CONFIG", raising=False)
    empty = config.load()  # ни файла, ни адреса: сервис запустится и спросит адрес на экране подключения
    assert empty.origin == "empty" and empty.sources == [] and empty.intake.generate_token

    monkeypatch.setenv("DOZORNY_PROMETHEUS_URL", "http://prom:9090")
    monkeypatch.setenv("DOZORNY_LOKI_URL", "http://loki:3100")
    monkeypatch.setenv("DOZORNY_LLM_MODEL", "big-one")
    cfg = config.load()
    assert cfg.origin == "env"
    assert [s["type"] for s in cfg.sources] == ["prometheus", "loki"] and cfg.llm.model == "big-one"
    assert cfg.discovery.auto and cfg.intake.poll[0].url == "http://prom:9090"

    deps = wiring.build(cfg)
    assert [c.name for c in deps.worker.collectors] == ["prometheus", "loki"] and len(deps.feeds) == 1
    assert deps.auto_map and deps.worker.collectors[0].auto
    # секрет dozorny придумал сам, сохранил рядом с базой и после перезапуска он тот же
    saved = (tmp_path / "data" / "token").read_text().strip()
    assert deps.token == saved and len(saved) >= 24
    deps.worker.store.close()
    assert wiring.build(config.load()).token == saved

    with pytest.raises(config.ConfigError, match="не найден"):
        config.load("missing.yaml")  # файл назван явно: его отсутствие это ошибка, а не повод брать адреса


# --- экран подключения ---


def probe_transport(alive=("prom", "loki", "ollama")):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host not in alive:
            raise httpx.ConnectError("Name or service not known")
        path = request.url.path
        if path == "/api/v1/targets":
            return httpx.Response(200, json=TARGETS)
        if path == "/api/v1/rules":
            return httpx.Response(200, json=RULES)
        if path == "/loki/api/v1/labels":
            return httpx.Response(200, json={"status": "success", "data": ["job", "service_name"]})
        if path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "qwen2.5:3b"}]})
        return httpx.Response(404)

    return httpx.MockTransport(handler)


def test_service_started_with_nothing_asks_for_an_address_and_connects_without_a_restart(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from dozorny.api import probe
    from dozorny.api.app import create_app

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DOZORNY_CONFIG", raising=False)
    monkeypatch.delenv("DOZORNY_PROMETHEUS_URL", raising=False)
    monkeypatch.setenv("DOZORNY_TOKEN", "s3cret")
    monkeypatch.setattr(probe, "TRANSPORT", probe_transport())
    deps = wiring.build(config.load())
    assert deps.origin == "empty" and deps.worker.collectors == [] and deps.feeds == []
    app = create_app(deps)
    reloads: list[int] = []

    async def reload():
        reloads.append(1)

    deps.reload = reload  # фоновые задачи в тесте не запускаем: они пошли бы в сеть
    client = TestClient(app)
    client.post("/login", content="token=s3cret", follow_redirects=False)

    first = client.get("/", follow_redirects=False)
    assert first.status_code == 303 and first.headers["location"] == "/setup"
    assert "пока ни к чему не подключён" in client.get("/setup").text

    # адрес с ошибкой: ничего не сохранено, сервис остался как был
    bad = client.post("/setup", content="prometheus=http://prom:9090&loki=http://nowhere:3100")
    assert bad.status_code == 422 and "Не подключено" in bad.text and "Name or service not known" in bad.text
    assert "сервисов найдено: 2, правил алертов: 2" in bad.text  # что ответило, показано тоже
    assert not (tmp_path / "data" / "setup.json").exists() and deps.worker.collectors == []
    assert client.post("/setup", content="prometheus=prom:9090").status_code == 422  # не адрес
    assert client.post("/setup", content="loki=http://loki:3100").status_code == 422  # без Prometheus нельзя

    ok = client.post(
        "/setup", content="prometheus=http://prom:9090/&loki=http://loki:3100&llm_base_url=http://ollama:11434/v1"
    )
    assert ok.status_code == 200 and "Подключено." in ok.text and "qwen2.5:3b на месте" in ok.text
    assert [c.name for c in deps.worker.collectors] == ["prometheus", "loki"] and len(deps.feeds) == 1
    assert deps.origin == "setup" and deps.auto_map and reloads == [1]
    assert json.loads((tmp_path / "data" / "setup.json").read_text())["prometheus"] == "http://prom:9090"
    assert client.get("/", follow_redirects=False).status_code == 200  # теперь открывается лента

    # после перезапуска адреса берутся из сохранённого, вводить заново не надо
    deps.worker.store.close()
    again = wiring.build(config.load())
    assert again.origin == "setup" and [c.name for c in again.worker.collectors] == ["prometheus", "loki"]
    assert again.worker.reasoner.base_url.startswith("http://ollama:11434")


def test_addresses_given_from_outside_cannot_be_changed_on_the_screen(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from dozorny.api import probe
    from dozorny.api.app import create_app

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(probe, "TRANSPORT", probe_transport())
    monkeypatch.delenv("DOZORNY_CONFIG", raising=False)
    monkeypatch.setenv("DOZORNY_TOKEN", "s3cret")
    monkeypatch.setenv("DOZORNY_PROMETHEUS_URL", "http://prom:9090")
    deps = wiring.build(config.load())
    client = TestClient(create_app(deps))
    client.post("/login", content="token=s3cret", follow_redirects=False)
    page = client.get("/setup").text
    assert "переменными окружения" in page and "забирает у Prometheus сам" in page and 'action="/setup"' not in page
    # менять нельзя, но страница не пустая: видно, отвечают ли источники и модель прямо сейчас
    assert "<h1>Источники</h1>" in page and "<b>Prometheus</b>" in page and "<b>Модель</b>" in page
    assert page.count("Отвечает") + page.count("Не отвечает") == 2
    assert client.post("/setup", content="prometheus=http://evil:9090", follow_redirects=False).status_code == 303
    assert deps.worker.collectors[0].url == "http://prom:9090" and not (tmp_path / "data" / "setup.json").exists()


# --- связи между сервисами ---


def test_links_are_read_from_connection_failures_and_from_nothing_else():
    from dozorny.core.links import extract

    text = """x205 17:56:46..17:57:44 [ОШИБКА]
    order 1 failed: OperationalError: failed to resolve host 'db': [Errno -2] Name or service not known
    connection to server at "pg.prod.svc" (10.0.0.5), port 5432 failed: Connection refused
    dial tcp redis:6379: connect: connection refused
    Get "http://orders:8080/api/v1/items": context deadline exceeded (Client.Timeout exceeded)
    HTTPConnectionPool(host='billing', port=8443): Max retries exceeded
    lookup kafka on 10.96.0.10:53: no such host
    connect ECONNREFUSED 10.1.2.3:9200
    request failed with status:500 code:404 after timeout
    order 2 created in 9 ms, see http://docs.example.com/guide
    upstream localhost:8080 refused"""
    found = extract(text)
    assert set(found) == {"db", "pg.prod.svc", "redis", "orders", "billing", "kafka", "10.1.2.3", "10.96.0.10"}
    assert found["pg.prod.svc"][0] == "5432" and found["redis"][0] == "6379" and found["db"][0] == ""
    assert "failed to resolve host" in found["db"][1]  # строка, по которой связь видна человеку


def test_link_seen_in_logs_lands_on_the_map_and_reaches_the_model():
    from dozorny.core import links

    store = SQLiteStore(":memory:")
    worker = make_worker(store)
    system_map = asyncio.run(discover([prometheus([])], [], START, auto=True))
    store.save_map(system_map.to_json(), START)
    assert "обращается" not in worker._system_context(alert(job="shop"))

    # расследование по shop: в его логах ошибка подключения к базе (её даёт подставной источник из conftest)
    worker.submit(alert(job="shop"))
    asyncio.run(worker.run_once())
    (link,) = store.links()
    assert (link["source"], link["target"], link["seen"]) == ("shop", "db", 1)
    assert "supersecret" not in link["example"]  # пример из лога маскируется, как и всё остальное

    seen = links.current_map(store)
    shop, db = seen.component("", "shop"), seen.component("", "db")
    assert shop.depends_on == ["db"] and "db" in shop.learned
    assert db.kind == "замечен в логах" and db.metrics_jobs == []  # мониторинг о нём не знает
    context = worker._system_context(alert(job="shop"))
    assert (
        "обращается к db (замечено в логах)" in context
        and "db: замечен в логах; мониторинг его не опрашивает" in context
    )

    # голый адрес из лога показываем как есть, но сервисом на карте он не становится
    store.note_link("shop", "172.23.0.4", "5432", 'connection to server at "172.23.0.4", port 5432 failed', START)
    seen = links.current_map(store)
    assert seen.component("", "shop").depends_on == ["db", "172.23.0.4:5432"]
    assert seen.component("", "172.23.0.4") is None
    store._db.execute("DELETE FROM links WHERE target = '172.23.0.4'")

    # та же связь во второй раз не плодит строк, только счётчик растёт
    worker.cooldown = timedelta(0)
    worker.submit(alert(job="shop"))
    asyncio.run(worker.run_once())
    assert [(row["target"], row["seen"]) for row in store.links()] == [("db", 2)]


def test_calls_between_services_are_taken_from_tracing_metrics_when_they_exist():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/rules":
            return httpx.Response(200, json=RULES)
        if request.url.path == "/api/v1/targets":
            return httpx.Response(200, json=TARGETS)
        if "traces_service_graph" in request.url.params["query"]:
            series = [{"metric": {"client": "shop", "server": "payments"}, "value": [0, "12"]}]
            return httpx.Response(200, json={"data": {"result": series}})
        return httpx.Response(400, json={"error": "unknown metric"})

    collector = PrometheusCollector(
        PrometheusConfig(type="prometheus", url="http://prom:9090"), transport=httpx.MockTransport(handler)
    )
    system_map = asyncio.run(discover([collector], [], START, auto=True))
    assert system_map.component("", "shop").depends_on == ["payments"] and system_map.notes == []


# --- Docker и карта, полная сразу при подключении ---

BOXES = [
    {
        "Id": "a1",
        "Names": ["/stand-shop-1"],
        "Image": "stand-shop",
        "State": "running",
        "Labels": {
            "com.docker.compose.project": "stand",
            "com.docker.compose.service": "shop",
            "com.docker.compose.depends_on": "db:service_healthy:false",
        },
    },
    {
        "Id": "b2",
        "Names": ["/stand-db-1"],
        "Image": "postgres:16",
        "State": "exited",
        "Labels": {"com.docker.compose.project": "stand", "com.docker.compose.service": "db"},
    },
    {
        "Id": "c3",
        "Names": ["/stand-cache-1"],
        "Image": "redis:7",
        "State": "running",
        "Labels": {"com.docker.compose.project": "stand", "com.docker.compose.service": "cache"},
    },
    {"Id": "d4", "Names": ["/someone-else"], "Image": "nginx", "State": "running", "Labels": {}},
]
DETAILS = {
    "a1": {
        "State": {"Status": "running", "StartedAt": "2026-01-01T11:00:05.123Z", "FinishedAt": "0001-01-01T00:00:00Z"},
        "RestartCount": 2,
        "HostConfig": {"Memory": 268435456},
        "Config": {"Env": ["CACHE_URL=redis://:topsecret@cache:6379/0", "PATH=/usr/bin"]},
    },
    "b2": {
        "State": {"Status": "exited", "ExitCode": 137, "OOMKilled": True, "FinishedAt": "2026-01-01T12:03:40.5Z"},
        "HostConfig": {"Memory": 0},
        "Config": {"Env": ["POSTGRES_PASSWORD=topsecret", "POSTGRES_USER=shop", "POSTGRES_DB=shop"]},
    },
}


def docker_source(**cfg):
    from dozorny.adapters.collect.docker import DockerCollector, DockerConfig

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/containers/json":
            return httpx.Response(200, json=BOXES)
        return httpx.Response(200, json=DETAILS.get(request.url.path.split("/")[2], {}))

    return DockerCollector(
        DockerConfig(type="docker", url="http://proxy:2375", **cfg), transport=httpx.MockTransport(handler)
    )


def test_docker_shows_every_container_and_who_needs_whom_right_at_connect():
    system_map = asyncio.run(discover([docker_source()], [], START, auto=True))
    shop, db = system_map.component("stand", "shop"), system_map.component("stand", "db")
    # связь с базой записана в docker compose, связь с кэшем видна по адресу в настройках
    assert shop.depends_on == ["cache", "db"] and shop.memory_limits == {"shop": "256Mi"}
    assert (db.replicas, db.down, db.kind) == (1, 1, "контейнер Docker")
    assert db.depends_on == []  # пользователь базы назван как сервис, но это не адрес: связи нет
    assert system_map.component("", "someone-else") is not None  # контейнер без проекта тоже на карте
    assert "Контейнеры Docker вне проектов" in system_map.describe("")
    text = system_map.describe("stand")
    assert "Проект Docker stand" in text and "db: контейнер Docker; реплик 1; упал 1 из 1" in text
    assert "topsecret" not in json.dumps(system_map.to_json())  # значения настроек никуда не уходят

    only = asyncio.run(discover([docker_source(project="stand")], [], START, auto=True))
    assert {c.name for c in only.components} == {"shop", "db", "cache"}


def test_docker_speaks_only_about_containers_that_are_in_trouble():
    (ev,) = asyncio.run(docker_source().collect(alert(job="shop"), START, END))
    # shop работает давно, cache тоже: про них ни слова. Сломана только база, от которой shop зависит
    assert ev.text == "db, от которого зависит shop: контейнер убит за превышение памяти в 12:03:40 (OOMKilled)"
    assert ev.stats == {"containers": 1} and "topsecret" not in ev.text
    assert asyncio.run(docker_source().collect(alert(job="cache"), START, END)) == []  # всё работает: молчим
    assert asyncio.run(docker_source().collect(alert(job="billing"), START, END)) == []  # алерт не про эту машину
    assert asyncio.run(docker_source().collect(alert(), START, END)) == []

    # сам сервис перезапустился внутри окна: это тоже повод сказать
    early = START - timedelta(hours=2)
    (ev,) = asyncio.run(docker_source().collect(alert(job="shop"), early, END))
    assert ev.text.splitlines()[0] == "shop: контейнер перезапущен в 11:00:05, всего перезапусков 2"


def test_stopped_container_says_whether_it_crashed_or_was_stopped():
    from dozorny.adapters.collect.docker import _Box

    def stopped(code):
        state = {"Status": "exited", "ExitCode": code, "FinishedAt": "2026-01-01T12:03:40Z"}
        return _Box({"Names": ["/x"], "State": "exited"}, {"State": state}).trouble(START)

    assert stopped(0) == "контейнер остановлен в 12:03:40, код выхода 0: завершился сам или остановлен командой"
    assert stopped(1).endswith("код выхода 1: упал с ошибкой") and stopped(137).endswith("убит сигналом KILL")


def test_flat_metrics_are_not_shown_to_the_model():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/rules":
            return httpx.Response(200, json={"data": {"groups": []}})
        if request.url.path == "/api/v1/query":
            return httpx.Response(200, json={"data": {"result": []}})
        query = request.url.params["query"]
        flat = [[START.timestamp() + i * 15, "1"] for i in range(10)]
        jump = [[START.timestamp() + i * 15, "100" if i < 5 else "900"] for i in range(10)]
        values = jump if "process_resident_memory" in query else flat
        return httpx.Response(200, json={"data": {"result": [{"metric": {"job": "shop"}, "values": values}]}})

    collector = PrometheusCollector(
        PrometheusConfig(type="prometheus", url="http://prom:9090"), transport=httpx.MockTransport(handler)
    )
    (ev,) = asyncio.run(collector.collect(alert("Custom", job="shop"), START, END))
    # сервис всё окно отвечал, процессор ровный: про них молчим. Память выросла в девять раз: показываем
    assert ev.text.startswith("Память процесса, байты") and ev.stats == {"series": 1}
    assert "Сервис отвечает" not in ev.text and "Процессор" not in ev.text


def test_prometheus_marks_services_found_by_docker_instead_of_duplicating_them():
    system_map = asyncio.run(discover([docker_source(), prometheus([])], [], START, auto=True))
    shops = [c for c in system_map.components if c.name == "shop"]
    assert len(shops) == 1 and shops[0].namespace == "stand" and shops[0].metrics_jobs == ["shop"]
    assert system_map.component("stand", "db").metrics_jobs == []  # база есть, а мониторинг её не опрашивает
    assert {a.namespace for a in system_map.alerts} == {"stand"}  # правила про shop легли в его проект
    # алерту без метки namespace достаётся описание проекта, в котором живёт его сервис
    assert system_map.home({"alertname": "A", "job": "shop"}, ["shop"]) == "stand"
    store = SQLiteStore(":memory:")
    store.save_map(system_map.to_json(), START)
    context = make_worker(store)._system_context(alert(job="shop"))
    assert "Проект Docker stand" in context and "обращается к cache, db" in context


def test_logs_tell_who_writes_them_and_whom_they_failed_to_reach_before_any_alert(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/values"):
            values = ["shop", "billing"] if path.split("/")[-2] == "service_name" else []
            return httpx.Response(200, json={"status": "success", "data": values})
        assert "refused" in request.url.params["query"]  # спрашиваем только строки с отказом подключения
        line = json.dumps({"level": "ERROR", "message": "dial tcp payments:8443: connect: connection refused"})
        result = [{"stream": {"service_name": "billing"}, "values": [["1", line]]}]
        return httpx.Response(200, json={"data": {"result": result}})

    loki_source = LokiCollector(LokiConfig(type="loki", url="http://loki:3100"), transport=httpx.MockTransport(handler))
    system_map = asyncio.run(discover([loki_source], [], START, auto=True))
    assert {(c.name, c.kind) for c in system_map.components} == {("shop", "пишет логи"), ("billing", "пишет логи")}
    assert system_map.found_links == [
        ("billing", "payments", "8443", "dial tcp payments:8443: connect: connection refused")
    ]
    assert "found_links" not in system_map.to_json()

    # найденное при осмотре сохраняется как связь и ложится на карту, без единого алерта
    from dozorny.core import links

    store = SQLiteStore(":memory:")
    deps = wiring.Deps(intakes={}, worker=make_worker(store), token="", discoverers=[loki_source], auto_map=True)
    asyncio.run(deps.refresh_map())
    asyncio.run(deps.refresh_map())  # второй осмотр ту же связь не дублирует и счётчик не накручивает
    assert [(r["source"], r["target"], r["seen"]) for r in store.links()] == [("billing", "payments", 1)]
    assert links.current_map(store).component("", "billing").depends_on == ["payments"]
    assert asyncio.run(discover([loki_source], ["prod"], START)).components == []  # при ручном списке не вмешивается


def test_services_known_only_to_cluster_metrics_get_on_the_map():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/rules":
            return httpx.Response(200, json={"data": {"groups": []}})
        if request.url.path == "/api/v1/targets":
            return httpx.Response(200, json=TARGETS)
        query = request.url.params["query"]
        if query == "kube_deployment_spec_replicas":
            series = [{"metric": {"namespace": "prod", "deployment": "orders"}, "value": [0, "3"]}]
            return httpx.Response(200, json={"data": {"result": series}})
        return httpx.Response(200, json={"data": {"result": []}})

    collector = PrometheusCollector(
        PrometheusConfig(type="prometheus", url="http://prom:9090"), transport=httpx.MockTransport(handler)
    )
    system_map = asyncio.run(discover([collector], [], START, auto=True))
    orders = system_map.component("prod", "orders")
    assert orders and (orders.replicas, orders.kind) == (3, "Deployment, по метрикам") and orders.metrics_jobs == []


def test_inside_a_cluster_kubernetes_is_connected_without_being_asked(tmp_path, monkeypatch):
    token = tmp_path / "token"
    token.write_text("x")
    monkeypatch.setattr(config, "IN_CLUSTER", token)
    types = [
        s["type"]
        for s in config.from_addresses({"prometheus": "http://prom:9090", "docker": "http://p:2375"})["sources"]
    ]
    assert types == ["docker", "prometheus", "kubernetes"]  # Docker первым: его строка должна открывать данные
    monkeypatch.setattr(config, "IN_CLUSTER", tmp_path / "missing")
    assert [s["type"] for s in config.from_addresses({"prometheus": "http://prom:9090"})["sources"]] == ["prometheus"]


def test_kubernetes_finds_namespaces_by_itself_when_none_are_named():
    from dozorny.adapters.collect.kubernetes import KubernetesCollector, KubernetesConfig

    asked: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        if request.url.path == "/api/v1/namespaces":
            names = ["prod", "kube-system", "kube-public"]
            return httpx.Response(200, json={"items": [{"metadata": {"name": n}} for n in names]})
        if request.url.path == "/apis/apps/v1/namespaces/prod/deployments":
            spec = {"replicas": 2, "template": {"spec": {"containers": [{"name": "orders", "image": "orders:1"}]}}}
            return httpx.Response(200, json={"items": [{"metadata": {"name": "orders"}, "spec": spec}]})
        return httpx.Response(200, json={"items": []})

    cluster = KubernetesCollector(KubernetesConfig(type="kubernetes"), transport=httpx.MockTransport(handler))
    system_map = asyncio.run(discover([cluster], [], START, auto=True))
    assert system_map.namespaces == ["prod"] and system_map.component("prod", "orders").replicas == 2
    assert not [p for p in asked if "kube-system" in p]  # служебные namespace не осматриваются


# --- что менялось в системе ---


def test_changes_between_two_looks_at_the_system_are_remembered():
    from dozorny.core import changes
    from dozorny.core.sysmap import AlertRule, Component, SystemMap

    def snapshot(at, image, started, down=0, extra=()):
        shop = Component("stand", "shop", "контейнер Docker", replicas=1, images=[image], started_at=started, down=down)
        db = Component(
            "stand",
            "db",
            "контейнер Docker",
            replicas=1,
            images=["postgres:16"],
            started_at="2026-01-01T08:00:00+00:00",
        )
        return SystemMap(at, ["stand"], [shop, db, *extra], [AlertRule("ShopDown", "stand")])

    first = snapshot(START, "shop:1", "2026-01-01T09:00:00+00:00")
    cache = Component("stand", "cache", "контейнер Docker", replicas=1)
    second = snapshot(END, "shop:2", "2026-01-01T12:03:10+00:00", extra=[cache])
    found = {(c.name, c.text): c.at for c in changes.diff(first, second)}
    # новая версия: время берётся из запуска контейнера, а не из момента осмотра
    assert found[("shop", "сменился образ: shop:1 → shop:2")] == datetime(2026, 1, 1, 12, 3, 10, tzinfo=UTC)
    assert ("cache", "появился (контейнер Docker)") in found and len(found) == 2

    third = snapshot(END + timedelta(minutes=2), "shop:2", "2026-01-01T12:06:00+00:00", down=1)
    texts = [c.text for c in changes.diff(second, third) if c.name == "shop"]
    assert texts == ["перезапущен", "перестал работать: не работает 1 из 1"] or set(texts) == {
        "перезапущен",
        "перестал работать: не работает 1 из 1",
    }
    assert "пропал: источники его больше не видят" in [c.text for c in changes.diff(second, third)]  # cache исчез
    assert changes.diff(third, third) == []

    store = SQLiteStore(":memory:")
    assert changes.record(store, None, first) == 0  # первый осмотр: вся система не «появилась»
    assert changes.record(store, first.to_json(), second) == 2
    assert [r["name"] for r in store.changes(START - timedelta(days=1))] == ["shop", "cache"]


def test_after_a_pause_in_watching_the_journal_admits_it_does_not_know_when():
    from dozorny.core import changes
    from dozorny.core.sysmap import AlertRule, Component, SystemMap

    def snapshot(at, stopped, started, group):
        cache = Component("stand", "cache", "контейнер Docker", replicas=1, stopped=stopped)
        shop = Component("stand", "shop", "контейнер Docker", replicas=1, started_at=started)
        return SystemMap(at, ["stand"], [cache, shop], [AlertRule("ShopDown", group)])

    old = snapshot(START - timedelta(days=2), 0, "2026-01-01T09:00:00+00:00", "")
    new = snapshot(START, 1, "2026-01-01T11:58:00+00:00", "stand")
    found = {c.name: c for c in changes.diff(old, new)}
    # кэш остановили где-то за два дня простоя: время осмотра ставится, но с оговоркой
    assert found["cache"].text == (
        "остановлен командой (когда именно, неизвестно: dozorny не смотрел за системой с 30.12 12:00)"
    )
    # время перезапуска сообщил Docker, оговорка не нужна
    assert found["shop"].text == "перезапущен" and found["shop"].at == datetime(2026, 1, 1, 11, 58, tzinfo=UTC)
    # правило переехало в группу своего сервиса: его никто не менял, в журнал это не попадает
    assert set(found) == {"cache", "shop"}

    # между двумя обычными осмотрами оговорки нет, а новое и убранное правило записываются
    near = snapshot(START - timedelta(minutes=2), 0, "2026-01-01T11:58:00+00:00", "stand")
    near.alerts = [AlertRule("ShopSlow", "stand")]
    texts = sorted(c.text for c in changes.diff(near, new))
    assert texts == ["добавлено правило алерта ShopDown", "остановлен командой", "убрано правило алерта ShopSlow"]


def test_change_before_the_alert_opens_the_data_for_the_model_and_nothing_else_does():
    from dozorny.core.sysmap import Component, SystemMap

    store = SQLiteStore(":memory:")
    worker = make_worker(store)
    shop = Component("", "shop", "job в Prometheus", replicas=1, metrics_jobs=["shop"], depends_on=["db"])
    system_map = SystemMap(
        START, [""], [shop, Component("", "db", "контейнер Docker"), Component("", "mail", "контейнер Docker")]
    )
    store.save_map(system_map.to_json(), START)
    now = datetime.now(UTC)
    store.note_change(now - timedelta(minutes=4), "", "db", "сменился образ: postgres:15 → postgres:16")
    store.note_change(now - timedelta(minutes=3), "", "mail", "перезапущен")  # не сосед: модели не показываем
    store.note_change(now - timedelta(hours=5), "", "shop", "перезапущен")  # слишком давно

    worker.submit(make_alert_now())
    asyncio.run(worker.run_once())
    first = store.get(1)["evidence"][0]
    assert first["title"].startswith("Что менялось в системе") and first["stats"] == {"changes": 1}
    assert "db: сменился образ: postgres:15 → postgres:16" in first["text"] and "mail" not in first["text"]
    assert "сменился образ" in worker.reasoner.prompts[-1].text  # это дошло до модели

    # ничего не менялось: этого куска в данных нет вовсе
    quiet = SQLiteStore(":memory:")
    calm = make_worker(quiet)
    quiet.save_map(system_map.to_json(), START)
    calm.submit(make_alert_now())
    asyncio.run(calm.run_once())
    assert all("менялось" not in ev["title"] for ev in quiet.get(1)["evidence"])


def make_alert_now():
    return Alert(
        "ShopHighErrorRate", "firing", {"alertname": "ShopHighErrorRate", "job": "shop"}, {}, datetime.now(UTC), "fp"
    )


def test_incomplete_look_does_not_overwrite_the_map_or_invent_changes():
    class Fine:
        name = "docker"

        async def discover(self, system_map):
            from dozorny.core.sysmap import Component

            system_map.components.append(Component("", "shop", "контейнер Docker", replicas=1))
            system_map.namespaces.append("")

    class Broken:
        name = "docker"

        async def discover(self, system_map):
            raise ConnectionError("proxy is down")

    store = SQLiteStore(":memory:")
    deps = wiring.Deps(intakes={}, worker=make_worker(store), token="", discoverers=[Fine()], auto_map=True)
    asyncio.run(deps.refresh_map())
    deps.discoverers = [Broken()]
    asyncio.run(deps.refresh_map())  # источник не ответил: карта остаётся прежней
    assert [c["name"] for c in store.latest_map()["components"]] == ["shop"]
    assert store.changes(START - timedelta(days=1)) == []  # и «shop пропал» в журнал не попало


# --- карта как схема ---


def test_scheme_puts_callers_on_the_left_and_shows_what_is_broken():
    from dozorny.api import graph
    from dozorny.core.sysmap import Component, SystemMap

    parts = [
        Component("stand", "loadgen", "контейнер Docker", replicas=1, depends_on=["shop"]),
        Component("stand", "shop", "контейнер Docker", replicas=1, depends_on=["db"], metrics_jobs=["shop"]),
        Component("stand", "db", "контейнер Docker", replicas=1, down=1),
        Component("stand", "mail", "контейнер Docker", replicas=1),
    ]
    now = datetime.now(UTC)
    items = [{"labels": {"job": "shop"}, "created_at": (now - timedelta(minutes=3)).isoformat()}]
    (group,) = graph.view(SystemMap(now, ["stand"], parts), items, now)
    node = {n["name"]: n for n in group["nodes"]}
    assert node["loadgen"]["x"] < node["shop"]["x"] < node["db"]["x"]  # цепочка идёт слева направо
    assert node["mail"]["loose"] and not node["db"]["loose"]  # сервис без связей стоит отдельно, не на схеме
    assert (node["db"]["state"], node["shop"]["state"], node["mail"]["state"]) == ("down", "alert", "ok")
    assert node["shop"]["recent"] == 1 and node["db"]["monitored"] is False and group["trouble"] == 2
    broken = [e for e in group["edges"] if e["broken"]]
    assert [(e["source"], e["target"]) for e in broken] == [("shop", "db")]  # авария придёт к shop по этой стрелке
    assert graph.layout(["a", "b"], [("a", "b"), ("b", "a")])["edges"]  # кольцо зависимостей раскладку не ломает
    # стрелка через слой идёт своей дорожкой, а не за спиной у сервиса, который стоит между
    far = graph.layout(["a", "b", "c"], [("a", "b"), ("b", "c"), ("a", "c")])
    assert " L" in next(e["d"] for e in far["edges"] if (e["source"], e["target"]) == ("a", "c"))
    # над схемой словами сказано, что сломано и кого это задевает
    head = graph.headline([group])
    assert head["mood"] == "bad" and head["text"].startswith("Не работает db.") and "Под ударом shop" in head["text"]
    assert graph.exporter_hint(["postgres:16-alpine"]) == "postgres_exporter"


def test_part_of_the_system_switched_off_as_a_whole_is_not_shown_as_an_outage():
    from dozorny.api import graph
    from dozorny.core.sysmap import Component, SystemMap

    def box(name, needs=(), stopped=0):
        return Component("stand", name, "контейнер Docker", replicas=1, depends_on=list(needs), stopped=stopped)

    now = datetime.now(UTC)
    parts = [
        box("zabbix-web", ["zabbix-db"], stopped=1),  # Zabbix выключили целиком: и базу, и тех, кто в неё ходит
        box("zabbix-db", stopped=1),
        box("shop", ["cache"]),  # а кэш остановили под работающим сервисом
        box("cache", stopped=1),
    ]
    (group,) = graph.view(SystemMap(now, ["stand"], parts), [], now)
    state = {n["name"]: n["state"] for n in group["nodes"]}
    assert state == {"zabbix-web": "stopped", "zabbix-db": "stopped", "shop": "ok", "cache": "down"}
    head = graph.headline([group])
    assert head["text"] == "Не работает cache. Под ударом shop: он обращается к упавшим."

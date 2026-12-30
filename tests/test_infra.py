"""Инфраструктура: серверы в разборе алерта и на карте."""

import asyncio
from datetime import UTC, datetime, timedelta

import httpx

from dozorny.adapters.collect.prometheus import PrometheusCollector, PrometheusConfig, host_of
from dozorny.core.discovery import discover
from dozorny.core.models import Alert

START = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
END = START + timedelta(minutes=5)


def alert(**labels):
    return Alert("A", "firing", {"alertname": "A", **labels}, {}, END, "f")


def series(metric, *values):
    return {"metric": metric, "values": [[START.timestamp() + i * 15, str(v)] for i, v in enumerate(values)]}


def collector(answers, seen=None):
    """answers: кусок запроса -> ряды. Что не названо, возвращается пустым."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/rules":
            return httpx.Response(200, json={"data": {"groups": []}})
        if request.url.path == "/api/v1/targets":
            return httpx.Response(200, json={"data": {"activeTargets": []}})
        query = request.url.params["query"]
        if seen is not None:
            seen.append(query)
        result = next((rows for part, rows in answers.items() if part in query), [])
        return httpx.Response(200, json={"data": {"result": result}})

    cfg = PrometheusConfig(type="prometheus", url="http://prom:9090")
    return PrometheusCollector(cfg, transport=httpx.MockTransport(handler))


def test_machine_of_the_alert_is_taken_from_its_labels():
    assert host_of(alert(instance="10.0.0.5:8000")) == "10.0.0.5"
    assert host_of(alert(instance="web1:9100", node="worker-3")) == "worker-3"  # явная метка узла важнее
    assert host_of(alert(job="shop")) == ""


def test_full_disk_and_exhausted_memory_of_the_server_reach_the_model_and_calm_numbers_do_not():
    seen: list[str] = []
    answers = {
        "node_filesystem_avail_bytes": [
            series({"mountpoint": "/"}, 0.5, 0.93),
            series({"mountpoint": "/boot"}, 0.2, 0.2),
        ],
        "node_memory_MemAvailable_bytes": [series({"instance": "web1:9100"}, 0.6, 0.55)],  # памяти хватает: молчим
        "node_vmstat_oom_kill": [series({"instance": "web1:9100"}, 0, 2)],
        "node_load5": [series({"instance": "web1:9100"}, 0.3, 0.4)],
    }
    (ev,) = asyncio.run(collector(answers, seen).collect(alert(instance="web1:8000"), START, END))
    # сервис слушает порт 8000, сборщик метрик машины 9100: ищем по имени машины, порт не важен
    assert any('instance=~"web1(:[0-9]+)?"' in q for q in seen)
    assert "Диск сервера занят, доля от 0 до 1 (mountpoint=/)" in ev.text and "0.93" in ev.text
    assert "mountpoint=/boot" not in ev.text and "Свободная память" not in ev.text and "Нагрузка" not in ev.text
    assert "Процессы, убитые сервером за нехватку памяти" in ev.text and ev.stats == {"series": 2}

    assert asyncio.run(collector({}).collect(alert(instance="web1:8000"), START, END)) == []  # всё спокойно
    odd: list[str] = []
    asyncio.run(collector({}, odd).collect(alert(instance='bad"name:1'), START, END))
    assert not [q for q in odd if "node_" in q]  # странное имя в запрос не подставляется


def test_servers_with_node_exporter_get_on_the_map_with_their_hardware():
    def instant(metric, value):
        return {"metric": metric, "value": [0, str(value)]}

    answers = {
        "node_uname_info": [instant({"instance": "web1:9100", "nodename": "web1", "job": "node"}, 1)],
        "node_cpu_seconds_total": [instant({"instance": "web1:9100"}, 8)],
        "node_memory_MemTotal_bytes": [instant({"instance": "web1:9100"}, 16 * 2**30)],
        "node_filesystem_avail_bytes": [instant({"instance": "web1:9100"}, 0.91)],
        "up{job": [instant({"instance": "web1:9100"}, 1)],
    }
    system_map = asyncio.run(discover([collector(answers)], [], START, auto=True))
    web = system_map.component("серверы", "web1")
    assert web.kind == "сервер" and web.facts == ["ядер 8", "память 16 ГиБ", "самый занятый диск заполнен на 91%"]
    assert system_map.title("серверы") == "Серверы"
    assert "- web1: сервер; ядер 8; память 16 ГиБ; самый занятый диск заполнен на 91%" in system_map.describe("серверы")
    assert system_map.notes == []


# --- узлы Kubernetes ---

NODES = [
    {
        "metadata": {"name": "worker-1"},
        "spec": {},
        "status": {
            "capacity": {"cpu": "8", "memory": "16777216Ki"},
            "conditions": [
                {"type": "Ready", "status": "False", "lastTransitionTime": "2026-01-01T12:02:10Z"},
                {"type": "DiskPressure", "status": "True"},
            ],
        },
    },
    {
        "metadata": {"name": "worker-2"},
        "spec": {},
        "status": {"capacity": {"cpu": "4"}, "conditions": [{"type": "Ready", "status": "True"}]},
    },
]


def cluster(nodes=NODES, forbidden=False, pods=()):
    from dozorny.adapters.collect.kubernetes import KubernetesCollector, KubernetesConfig

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/v1/nodes":
            return httpx.Response(403) if forbidden else httpx.Response(200, json={"items": list(nodes)})
        if path == "/api/v1/namespaces":
            return httpx.Response(200, json={"items": [{"metadata": {"name": "prod"}}]})
        if path.endswith("/pods"):
            return httpx.Response(200, json={"items": list(pods)})
        return httpx.Response(200, json={"items": []})

    return KubernetesCollector(KubernetesConfig(type="kubernetes"), transport=httpx.MockTransport(handler))


def test_cluster_nodes_get_on_the_map_and_the_broken_one_is_marked():
    system_map = asyncio.run(discover([cluster()], [], START, auto=True))
    bad, good = system_map.component("серверы", "worker-1"), system_map.component("серверы", "worker-2")
    assert bad.kind == "узел Kubernetes" and bad.down == 1 and good.down == 0
    assert bad.facts[:2] == ["ядер 8", "память 16 ГиБ"] and "не хватает места на диске (DiskPressure)" in bad.facts
    # права читать узлы может не быть: карта строится без них, а не падает
    quiet = asyncio.run(discover([cluster(forbidden=True)], [], START, auto=True))
    assert quiet.notes == [] and not [c for c in quiet.components if c.namespace == "серверы"]


def test_node_trouble_is_told_only_when_the_alert_or_its_pods_are_on_that_node():
    (ev,) = asyncio.run(cluster().collect(alert(node="worker-1"), START, END))
    assert (
        ev.text
        == "Узлы с проблемами:\nУзел worker-1: не готов (NotReady) с 12:02:10, не хватает места на диске (DiskPressure)"
    )
    assert asyncio.run(cluster().collect(alert(node="worker-2"), START, END)) == []  # узел здоров: молчим
    assert asyncio.run(cluster().collect(alert(job="shop"), START, END)) == []

    waiting = {"waiting": {"reason": "CrashLoopBackOff", "message": "back-off"}}
    pod = {
        "metadata": {"name": "orders-1"},
        "spec": {"nodeName": "worker-1"},
        "status": {"phase": "Running", "containerStatuses": [{"name": "orders", "restartCount": 7, "state": waiting}]},
    }
    (ev,) = asyncio.run(cluster(pods=[pod]).collect(alert(namespace="prod"), START, END))
    assert "Узел worker-1: не готов" in ev.text and ev.stats["problem_nodes"] == 1  # под лежит на больном узле
    (ev,) = asyncio.run(cluster(pods=[]).collect(alert(namespace="prod"), START, END))
    assert "Узлы с проблемами" not in ev.text and "problem_nodes" not in ev.stats  # без повода про узлы ни слова


# --- соседи сервиса: база, кэш, очередь, проверки снаружи ---


def flat(value, n=10):
    return [value] * n


def test_database_of_the_service_is_checked_through_the_map_and_speaks_only_when_it_is_in_trouble():
    seen: list[str] = []
    exporter = {"instance": "pg-exporter:9187", "job": "postgres", "server": "db:5432"}
    answers = {
        "pg_stat_database_numbackends": [series({}, 0.2, 0.2, 0.97, 1.0)],
        "pg_locks_count": [series({}, 0, 0, 0, 0)],
        "pg_up": [series(exporter, *flat(1))],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/rules":
            return httpx.Response(200, json={"data": {"groups": []}})
        query = request.url.params["query"]
        seen.append(query)
        if query == "last_over_time(pg_settings_max_connections[2h])":
            return httpx.Response(200, json={"data": {"result": [{"metric": exporter, "value": [0, "100"]}]}})
        result = next((rows for part, rows in answers.items() if part in query), [])
        return httpx.Response(200, json={"data": {"result": result}})

    cfg = PrometheusConfig(type="prometheus", url="http://prom:9090")
    source = PrometheusCollector(cfg, transport=httpx.MockTransport(handler))

    # алерт про shop, а база db известна только по карте: она приходит служебной меткой
    needy = alert(job="shop", __needs="db,cache")
    (ev,) = asyncio.run(source.collect(needy, START, END))
    # сначала слова о том, что это значит, потом цифра как подтверждение
    assert ev.text.startswith("Postgres db: подключения к базе почти кончились, новым запросам подключиться некуда.")
    assert "Занято подключений, доля от предела: в начале 0.2" in ev.text and ev.stats == {"series": 1}
    assert "отвечает" not in ev.text and "блокировок" not in ev.text  # база жива, блокировок нет: молчим
    assert any('{job="postgres",instance="pg-exporter:9187"}' in q for q in seen)
    assert any(
        'pg_locks_count{job="postgres",instance="pg-exporter:9187",mode="accessexclusivelock"}' in q for q in seen
    )

    seen.clear()
    assert asyncio.run(source.collect(alert(job="billing"), START, END)) == []  # у billing базы нет: её не трогаем
    assert not [q for q in seen if q.startswith("sum(pg_") or q.startswith("pg_up")]


def test_every_pack_asks_valid_queries_and_keeps_quiet_on_healthy_numbers():
    from dozorny.adapters.collect.prometheus import PACKS

    healthy = {
        "Postgres": [1, 0.2, 0, 3, 0, 0.1],
        "Redis": [1, 0.4, 0, 0, 0.1],
        "Kafka": [3, 10, 0],
        "RabbitMQ": [5, 5, 0, 0],
        "Проверка снаружи": [1, 0.2, 90, 200],
    }
    broken = {
        "Postgres": [0, 0.95, 1, 120, 2, 50],
        "Redis": [0, 0.97, 5, 3, 0.9],
        "Kafka": [2, 50000, 4],
        "RabbitMQ": [90000, 90000, 1, 1],
        "Проверка снаружи": [0, 9, 3, 502],
    }
    for pack in PACKS:
        assert len(pack.asks) == len(healthy[pack.name]) == len(broken[pack.name])
        for (meaning, title, expr, worth), calm, bad in zip(
            pack.asks, healthy[pack.name], broken[pack.name], strict=True
        ):
            assert "{T" in expr and expr.count("(") == expr.count(")"), expr
            assert meaning and meaning[0].islower() and not meaning.endswith("."), meaning
            assert not worth(flat(calm)), f"{pack.name}: {title} шумит на здоровом значении"
            # беда это переход от здорового значения к плохому, как бывает в жизни
            assert worth([calm] * 5 + [bad] * 5), f"{pack.name}: {title} молчит о беде"


def test_service_watched_by_an_exporter_counts_as_monitored_on_the_map():
    from dozorny.core.sysmap import Component

    class Docker:
        name = "docker"

        async def discover(self, system_map):
            system_map.components += [
                Component("stand", "db", "контейнер Docker"),
                Component("stand", "shop", "контейнер Docker"),
            ]
            system_map.namespaces.append("stand")

    exporter = {"instance": "pg-exporter:9187", "job": "postgres", "server": "db:5432"}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/v1/rules":
            return httpx.Response(200, json={"data": {"groups": []}})
        if path == "/api/v1/targets":
            return httpx.Response(200, json={"data": {"activeTargets": []}})
        found = (
            [{"metric": exporter, "value": [0, "100"]}]
            if request.url.params["query"] == "last_over_time(pg_settings_max_connections[2h])"
            else []
        )
        return httpx.Response(200, json={"data": {"result": found}})

    source = PrometheusCollector(
        PrometheusConfig(type="prometheus", url="http://p:9090"), transport=httpx.MockTransport(handler)
    )
    system_map = asyncio.run(discover([Docker(), source], [], START, auto=True))
    db, shop = system_map.component("stand", "db"), system_map.component("stand", "shop")
    assert db.metrics_jobs == ["postgres"] and db.facts == ["Postgres"] and shop.metrics_jobs == []


def test_exporter_is_tied_to_what_it_watches_and_not_to_itself_or_to_a_user_name():
    from dozorny.adapters.collect.docker import _Box
    from dozorny.adapters.collect.prometheus import mentions

    exporter = {"instance": "postgres-exporter:9187", "job": "postgres", "server": "db:5432"}
    assert (
        mentions(exporter, "db") and not mentions(exporter, "postgres-exporter") and not mentions(exporter, "postgres")
    )
    assert mentions({"instance": "https://shop.example.com/health", "job": "blackbox"}, "shop")  # других меток нет

    # в адресе базы пользователь назван как сервис shop: связью считается только сама база
    env = {"Config": {"Env": ["DATA_SOURCE_NAME=postgresql://shop:secret@db:5432/shop?sslmode=disable"]}}
    box = _Box({"Names": ["/exporter"], "State": "running"}, env)
    assert box.mentions(["db", "shop"]) == ["db"]


# --- хосты Zabbix и остановленные контейнеры ---


def test_zabbix_hosts_get_on_the_map_with_their_current_problems(monkeypatch):
    from dozorny.adapters.collect.zabbix import ZabbixCollector, ZabbixConfig

    monkeypatch.setenv("ZABBIX_TOKEN", "t")

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        body = json.loads(request.content)
        method = body["method"]
        if method == "apiinfo.version":
            result = "7.0.3"
        elif method == "host.get":
            assert body["params"]["filter"] == {"status": "0"}
            result = [
                {
                    "hostid": "10683",
                    "host": "shop",
                    "name": "Сервис заказов shop",
                    "interfaces": [{"available": "1"}],
                    "tags": [{"tag": "service", "value": "shop"}],
                },
                {"hostid": "10700", "host": "edge-1", "name": "edge-1", "interfaces": [{"available": "2"}], "tags": []},
            ]
        else:
            result = [
                {"description": "База db недоступна по сети", "priority": "4", "hosts": [{"hostid": "10683"}]},
                {"description": "Сервис shop отвечает ошибками", "priority": "4", "hosts": [{"hostid": "10683"}]},
            ]
        return httpx.Response(200, json={"jsonrpc": "2.0", "result": result, "id": 1})

    source = ZabbixCollector(ZabbixConfig(type="zabbix", url="http://zbx"), transport=httpx.MockTransport(handler))
    system_map = asyncio.run(discover([source], [], START, auto=True))
    shop, edge = system_map.component("серверы", "shop"), system_map.component("серверы", "edge-1")
    assert shop.kind == "хост Zabbix" and shop.down == 0 and edge.down == 1  # до edge-1 Zabbix не достучался
    assert shop.facts[:2] == ["Сервис заказов shop", "service: shop"]
    assert shop.facts[2] == "проблем сейчас 2: База db недоступна по сети; Сервис shop отвечает ошибками"
    assert "хост Zabbix; Сервис заказов shop" in system_map.describe("серверы")
    assert asyncio.run(discover([source], ["prod"], START)).components == []  # при ручном списке не вмешивается


def test_container_stopped_by_command_is_not_shown_as_a_crash_unless_someone_needs_it():
    from dozorny.api import graph
    from dozorny.core import changes
    from dozorny.core.sysmap import Component, SystemMap

    parts = [
        Component("stand", "shop", "контейнер Docker", replicas=1, depends_on=["db"]),
        Component("stand", "db", "контейнер Docker", replicas=1, stopped=1),
        Component("stand", "zabbix", "контейнер Docker", replicas=1, stopped=1),
        Component("stand", "bot", "контейнер Docker", replicas=1, down=1),
    ]
    now = datetime.now(UTC)
    system_map = SystemMap(now, ["stand"], parts)
    (group,) = graph.view(system_map, [], now)
    state = {n["name"]: n["state"] for n in group["nodes"]}
    # zabbix просто выключен: это не авария. db тоже выключен, но к нему ходит shop: для shop это авария
    assert state == {"shop": "ok", "db": "down", "zabbix": "stopped", "bot": "down"}
    assert graph.headline([group])["down"] == 2
    assert "остановлен командой 1 из 1" in system_map.describe("stand") and "упал 1 из 1" in system_map.describe(
        "stand"
    )

    before = SystemMap(now, ["stand"], [Component("stand", "zabbix", "контейнер Docker", replicas=1)])
    after = SystemMap(now, ["stand"], [Component("stand", "zabbix", "контейнер Docker", replicas=1, stopped=1)])
    assert [c.text for c in changes.diff(before, after)] == ["остановлен командой"]
    assert [c.text for c in changes.diff(after, before)] == ["снова запущен"]


def test_exporter_that_went_silent_is_itself_the_clue():
    """Блокировка таблицы в Postgres вешает и сборщик метрик: о базе нет ни одной цифры, но его молчание видно."""
    exporter = {"instance": "pg-exporter:9187", "job": "postgres", "server": "db:5432"}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/rules":
            return httpx.Response(200, json={"data": {"groups": []}})
        query = request.url.params["query"]
        if query == "last_over_time(pg_settings_max_connections[2h])":
            return httpx.Response(200, json={"data": {"result": [{"metric": exporter, "value": [0, "100"]}]}})
        found = [series({}, 1, 1, 1, 0, 0, 0, 1)] if query == 'up{job="postgres",instance="pg-exporter:9187"}' else []
        return httpx.Response(200, json={"data": {"result": found}})

    source = PrometheusCollector(
        PrometheusConfig(type="prometheus", url="http://p:9090"), transport=httpx.MockTransport(handler)
    )
    (ev,) = asyncio.run(source.collect(alert(job="shop", __needs="db"), START, END))
    # база названа прямо и по имени: на слове «система» модель так и отвечала «система зависла»
    assert ev.text.startswith(
        "Postgres db: сборщик метрик базы перестал отвечать: скорее всего, сама база данных db зависла или недоступна."
    )
    assert "минимум 0" in ev.text and ev.stats == {"series": 1}


def test_database_with_the_same_name_from_another_project_is_not_blamed():
    """В двух проектах Docker есть свой db. Сборщик метрик стоит только у одного, и к чужому алерту он не относится."""
    from conftest import make_worker

    from dozorny.adapters.store.sqlite import SQLiteStore
    from dozorny.core.sysmap import Component, SystemMap

    exporter = {"instance": "pg-exporter:9187", "job": "postgres", "server": "db:5432"}
    asked: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/rules":
            return httpx.Response(200, json={"data": {"groups": []}})
        query = request.url.params["query"]
        asked.append(query)
        if query == "last_over_time(pg_settings_max_connections[2h])":
            return httpx.Response(200, json={"data": {"result": [{"metric": exporter, "value": [0, "100"]}]}})
        found = [series({}, 0.2, 0.2, 0.97, 1.0)] if "pg_stat_database_numbackends" in query else []
        return httpx.Response(200, json={"data": {"result": found}})

    def ask(**labels):  # каждый раз новый источник: найденные сборщики он какое-то время помнит
        cfg = PrometheusConfig(type="prometheus", url="http://p:9090")
        source = PrometheusCollector(cfg, transport=httpx.MockTransport(handler))
        return asyncio.run(source.collect(alert(service="bot", __needs="db", **labels), START, END))

    # карта знает, что job postgres смотрит за db из проекта stand: для алерта из проекта bots он чужой
    assert ask(__not_jobs="postgres") == []
    assert not [q for q in asked if 'job="postgres"' in q]  # про чужую базу даже не спрашивали
    # в Kubernetes то же самое видно по метке namespace у самого сборщика
    exporter["namespace"] = "staging"
    assert ask(namespace="prod") == []
    exporter["namespace"] = "prod"
    (ev,) = ask(namespace="prod")
    assert ev.text.startswith("Postgres db: подключения к базе почти кончились")

    # откуда берётся список чужих job: из карты, по проекту, в котором живёт сервис из алерта
    store = SQLiteStore(":memory:")
    parts = [
        Component("stand", "shop", "контейнер Docker", depends_on=["db"], metrics_jobs=["shop"]),
        Component("stand", "db", "контейнер Docker", metrics_jobs=["postgres"]),
        Component("bots", "bot", "контейнер Docker", depends_on=["db"]),
        Component("bots", "db", "контейнер Docker"),
    ]
    store.save_map(SystemMap(START, ["stand", "bots"], parts).to_json(), START)
    worker = make_worker(store)
    assert worker._neighbourhood(alert(service="bot", project="bots")) == (["db"], ["postgres", "shop"])
    assert worker._neighbourhood(alert(job="shop")) == (["db"], [])  # своя база остаётся своей
    # алерт про сам db: имя на карте не одно, и проект из меток решает, о котором речь
    assert worker._neighbourhood(alert(service="db", project="bots")) == ([], ["postgres", "shop"])
    assert worker._neighbourhood(alert(service="nobody")) == ([], [])  # сервиса на карте нет: гадать не о чем


def test_silent_probe_exporter_says_nothing_about_the_service_itself():
    """Сборщик проверок снаружи стоит отдельно от сервиса: его молчание не значит, что сервис завис."""
    probe = {"instance": "https://shop.example.com", "job": "blackbox"}
    asked: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/rules":
            return httpx.Response(200, json={"data": {"groups": []}})
        query = request.url.params["query"]
        asked.append(query)
        if query == "last_over_time(probe_success[2h])":
            return httpx.Response(200, json={"data": {"result": [{"metric": probe, "value": [0, "1"]}]}})
        found = [series({}, 1, 1, 0, 0)] if query.startswith("up{") else []
        return httpx.Response(200, json={"data": {"result": found}})

    cfg = PrometheusConfig(type="prometheus", url="http://p:9090")
    source = PrometheusCollector(cfg, transport=httpx.MockTransport(handler))
    assert asyncio.run(source.collect(alert(service="shop.example.com"), START, END)) == []
    assert any(q.startswith("probe_success{") for q in asked) and not [q for q in asked if q.startswith("up{")]

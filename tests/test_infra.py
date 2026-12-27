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

"""Источник Kubernetes на подставных ответах API: формат как у настоящего кластера."""

import asyncio
from datetime import UTC, datetime, timedelta

import httpx

from dozorny.adapters.collect.kubernetes import KubernetesCollector, KubernetesConfig
from dozorny.adapters.collect.prometheus import PrometheusCollector, PrometheusConfig
from dozorny.core.discovery import discover
from dozorny.core.models import Alert, Check, Playbook
from dozorny.core.sysmap import SystemMap
from dozorny.reduce import events as ev

START = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
END = START + timedelta(minutes=10)


def event(minute, kind_of, reason, name, message, kind="Pod", count=1):
    return {
        "lastTimestamp": (START + timedelta(minutes=minute)).isoformat().replace("+00:00", "Z"),
        "type": kind_of,
        "reason": reason,
        "message": message,
        "count": count,
        "involvedObject": {"kind": kind, "name": name},
    }


def deployment(name, replicas, available, env=None, memory="192Mi"):
    container = {
        "name": name,
        "image": f"polygon/{name}:dev",
        "env": env or [],
        "resources": {"limits": {"memory": memory}},
    }
    return {
        "metadata": {"name": name},
        "spec": {"replicas": replicas, "template": {"spec": {"containers": [container]}}},
        "status": {"availableReplicas": available, "conditions": [{"lastUpdateTime": "2026-01-01T12:07:02Z"}]},
    }


API = {
    "/api/v1/namespaces/shop/events": [
        event(
            7, "Normal", "ScalingReplicaSet", "worker", "Scaled down replica set worker-74b66 from 1 to 0", "Deployment"
        ),
        event(7, "Normal", "Killing", "worker-74b66-xnptz", "Stopping container worker"),
        event(8, "Warning", "BackOff", "orders-6744c-bndrp", "Back-off restarting failed container orders", count=4),
        event(9, "Warning", "BackOff", "orders-6744c-fcdlf", "Back-off restarting failed container orders", count=3),
        event(3, "Normal", "Pulled", "gateway-5fb69-9p6r5", "Container image already present"),
        event(-30, "Warning", "Failed", "old-pod", "давнее событие вне окна"),
        event(
            25,
            "Normal",
            "ScalingReplicaSet",
            "rabbitmq",
            "Scaled up replica set rabbitmq-5b9c4 from 0 to 1",
            "Deployment",
        ),
    ],
    "/api/v1/namespaces/shop/pods": [
        {
            "metadata": {"name": "gateway-5fb69-9p6r5"},
            "status": {
                "phase": "Running",
                "containerStatuses": [
                    {
                        "name": "gateway",
                        "ready": True,
                        "restartCount": 3,
                        "state": {"running": {}},
                        # перезапуск был вчера: к сегодняшнему алерту он отношения не имеет
                        "lastState": {
                            "terminated": {"reason": "Error", "exitCode": 1, "finishedAt": "2025-12-31T09:00:00Z"}
                        },
                    }
                ],
            },
        },
        {
            "metadata": {"name": "orders-6744c-bndrp"},
            "status": {
                "phase": "Running",
                "containerStatuses": [
                    {
                        "name": "orders",
                        "ready": False,
                        "restartCount": 5,
                        "state": {"waiting": {"reason": "CrashLoopBackOff"}},
                        "lastState": {
                            "terminated": {"reason": "OOMKilled", "exitCode": 137, "finishedAt": "2026-01-01T12:08:40Z"}
                        },
                    }
                ],
            },
        },
    ],
    "/apis/apps/v1/namespaces/shop/deployments": [
        deployment("gateway", 2, 2, env=[{"name": "ORDERS_URL", "value": "http://orders:8000"}]),
        deployment(
            "orders", 2, 1, env=[{"name": "DATABASE_URL", "valueFrom": {"secretKeyRef": {"name": "s", "key": "k"}}}]
        ),
        deployment("worker", 0, 0),
    ],
    "/apis/apps/v1/namespaces/shop/statefulsets": [deployment("postgres", 1, 1, memory="384Mi")],
    "/apis/apps/v1/namespaces/shop/daemonsets": [],
}


def kubernetes(seen=None, **overrides):
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request.url.path)
        return httpx.Response(200, json={"items": API[request.url.path]})

    cfg = KubernetesConfig(type="kubernetes", url="http://k8s", token_file="/nonexistent", **overrides)
    return KubernetesCollector(cfg, transport=httpx.MockTransport(handler))


def alert(**labels):
    return Alert("A", "firing", {"alertname": "A", **labels}, {}, END, "f")


def test_events_are_grouped_warnings_first_and_routine_is_hidden():
    (evidence,) = asyncio.run(kubernetes().collect(alert(namespace="shop"), START, END))
    lines = evidence.text.splitlines()
    assert lines[1].startswith("12:08:00..12:09:00 Warning BackOff Pod/orders-") and lines[1].endswith("(x7)")
    assert "Scaled down replica set worker-74b66 from 1 to 0" in evidence.text
    assert "обычных событий запуска подов скрыто: 1" in evidence.text
    assert "давнее событие" not in evidence.text
    # событие позже конца окна остаётся: Kubernetes двигает время повторяющегося события вперёд
    assert "Scaled up replica set rabbitmq-5b9c4 from 0 to 1" in evidence.text
    assert evidence.stats == {"events": 6, "problem_pods": 1}


def test_scaled_to_zero_and_missing_replicas_are_stated_in_words():
    (evidence,) = asyncio.run(kubernetes().collect(alert(namespace="shop"), START, END))
    assert "Deployment worker: задано реплик 0, работает 0, последнее изменение состояния в 12:07:02" in evidence.text
    assert "Deployment orders: задано реплик 2, работает 1" in evidence.text
    assert "Deployment gateway" not in evidence.text and "StatefulSet postgres" not in evidence.text


def test_crashlooping_container_shows_why_the_previous_run_died():
    (evidence,) = asyncio.run(kubernetes().collect(alert(namespace="shop"), START, END))
    line = next(x for x in evidence.text.splitlines() if x.startswith("Pod orders-6744c-bndrp"))
    assert "ждёт запуска, причина CrashLoopBackOff" in line
    assert "прошлый запуск завершился: OOMKilled, код 137 в 12:08:40" in line and "перезапусков 5" in line
    assert "gateway-5fb69" not in evidence.text.split("Поды с проблемами:")[1]


def test_alert_without_namespace_label_does_not_touch_the_cluster():
    seen: list[str] = []
    assert asyncio.run(kubernetes(seen).collect(alert(job="x"), START, END)) == []
    assert seen == []


def test_pod_name_is_reduced_to_its_service():
    assert ev.owner("Pod", "orders-6744cbd4d9-bndrp") == "orders"
    assert ev.owner("Pod", "monitoring-prometheus-node-exporter-bbd7s") == "monitoring-prometheus-node-exporter"
    assert ev.owner("Pod", "postgres-0") == "postgres-0"
    assert ev.owner("Deployment", "worker-bndrp") == "worker-bndrp"


def test_empty_events_render():
    assert ev.render([]) == "событий за окно нет"


def prometheus_for_discovery():
    targets = [
        {"labels": {"namespace": "shop", "job": "gateway", "service": "gateway", "pod": "gateway-5fb69-9p6r5"}},
        {"labels": {"namespace": "shop", "job": "postgres", "pod": "postgres-0"}},
        {"labels": {"namespace": "monitoring", "job": "kube-state-metrics", "pod": "ksm-1"}},
    ]
    rules = [
        {
            "name": "HighErrorRate",
            "labels": {"namespace": "shop"},
            "annotations": {"summary": "много ошибок"},
            "query": "x",
        },
        {"name": "QueueBacklog", "labels": {}, "query": 'sum(rabbitmq_queue_messages_ready{namespace="shop"}) > 200'},
        {"name": "NodeDown", "labels": {}, "query": "up == 0"},
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/targets"):
            return httpx.Response(200, json={"data": {"activeTargets": targets}})
        return httpx.Response(200, json={"data": {"groups": [{"rules": rules}]}})

    cfg = PrometheusConfig(type="prometheus", url="http://prom", queries=[{"name": "q", "expr": "up"}])
    return PrometheusCollector(cfg, transport=httpx.MockTransport(handler))


def test_discovery_builds_a_map_from_the_cluster_and_monitoring():
    system_map = asyncio.run(discover([kubernetes(), prometheus_for_discovery()], ["shop"], START))
    gateway = system_map.component("shop", "gateway")
    assert gateway.replicas == 2 and gateway.depends_on == ["orders"] and gateway.metrics_jobs == ["gateway"]
    assert gateway.memory_limits == {"gateway": "192Mi"}
    # ссылка на базу лежит в секрете: её значения агент не видит и связь не выдумывает
    assert system_map.component("shop", "orders").depends_on == []
    assert system_map.component("shop", "postgres").kind == "StatefulSet"
    assert sorted(a.name for a in system_map.alerts) == ["HighErrorRate", "QueueBacklog"]

    text = system_map.describe("shop")
    assert (
        "- gateway: Deployment; реплик 2; обращается к orders; метрики под job gateway; лимит памяти gateway 192Mi"
        in text
    )
    assert "- worker: Deployment; реплик 0; мониторинг его не опрашивает" in text
    assert "Алерты, настроенные для этого namespace: HighErrorRate, QueueBacklog" in text
    assert system_map.describe("other") == ""
    assert SystemMap.from_json(system_map.to_json()).describe("shop") == text


def test_discovery_survives_an_unreachable_source():
    class Dead:
        name = "dead"

        async def discover(self, system_map):
            raise ConnectionError("no route")

    system_map = asyncio.run(discover([Dead(), kubernetes()], ["shop"], START))
    assert len(system_map.components) == 4
    assert system_map.notes == ["dead: осмотреть не удалось (ConnectionError: no route)"]


def test_playbook_commands_get_alert_labels_and_unfit_checks_are_dropped():
    playbook = Playbook(
        "k8s",
        {},
        "",
        (
            Check("Состояние подов", "kubectl -n $namespace get pods"),
            Check("Что с подом $pod", "kubectl -n $namespace describe pod $pod"),
            Check("История выкладок $deployment", "kubectl -n $namespace rollout history deploy/$deployment"),
            Check("Цена в долларах", "echo $$5"),
        ),
    )
    ready = playbook.for_alert(alert(namespace="shop", pod="orders-1"))
    assert [c.command for c in ready.checks] == [
        "kubectl -n shop get pods",
        "kubectl -n shop describe pod orders-1",
        "echo $5",
    ]
    assert ready.checks[1].title == "Что с подом orders-1"

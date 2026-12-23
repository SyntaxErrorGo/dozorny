"""Адаптеры источников на подставных ответах: сеть не нужна, формат ответов как у настоящих систем."""

import asyncio
import json
from datetime import UTC, datetime, timedelta

import httpx

from dozorny.adapters.collect.opensearch import OpenSearchCollector, OpenSearchConfig
from dozorny.adapters.collect.prometheus import PrometheusCollector, PrometheusConfig
from dozorny.core.models import Alert

START = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
END = START + timedelta(minutes=5)


def alert(**labels):
    return Alert("A", "firing", {"alertname": "A", **labels}, {}, END, "f")


def prometheus(queries, seen):
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.params["query"])
        values = [[START.timestamp() + i * 15, "0"] for i in range(10)] + [[START.timestamp() + 150, "0.9"]]
        result = [{"metric": {"__name__": "x", "deployment": "worker"}, "values": values}]
        return httpx.Response(200, json={"status": "success", "data": {"resultType": "matrix", "result": result}})

    cfg = PrometheusConfig(type="prometheus", url="http://prom:9090", queries=queries)
    return PrometheusCollector(cfg, transport=httpx.MockTransport(handler))


QUERIES = [
    {"name": "Ошибки сервиса", "expr": 'rate(errors{job="$job"}[1m])'},
    {"name": "Реплики", "expr": 'replicas{namespace="$namespace",deployment="$deployment"}'},
    {"name": "Очередь", "expr": 'queue{namespace="$namespace"}'},
]


def test_prometheus_runs_only_queries_whose_labels_the_alert_has():
    seen: list[str] = []
    collector = prometheus(QUERIES, seen)
    (ev,) = asyncio.run(collector.collect(alert(namespace="shop", deployment="worker"), START, END))
    assert seen == ['replicas{namespace="shop",deployment="worker"}', 'queue{namespace="shop"}']
    assert "Ошибки сервиса" not in ev.text
    assert "Реплики (deployment=worker): " in ev.text and "максимум 0.9 в 12:02:30" in ev.text
    assert ev.stats == {"series": 2}


def test_prometheus_returns_nothing_when_no_query_fits_the_alert():
    seen: list[str] = []
    assert asyncio.run(prometheus(QUERIES, seen).collect(alert(pod="worker-1"), START, END)) == []
    assert seen == []


def test_promql_regex_with_dollar_is_not_mistaken_for_a_label():
    seen: list[str] = []
    collector = prometheus([{"name": "q", "expr": 'up{job=~"api$"}'}], seen)
    asyncio.run(collector.collect(alert(), START, END))
    assert seen == ['up{job=~"api$"}']


def opensearch(seen, hits, **overrides):
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(
            200, json={"hits": {"total": {"value": len(hits)}, "hits": [{"_source": h} for h in hits]}}
        )

    cfg = OpenSearchConfig(type="opensearch", url="http://os:9200", **overrides)
    return OpenSearchCollector(cfg, transport=httpx.MockTransport(handler))


def test_opensearch_reads_the_first_present_message_field():
    hits = [
        {"@timestamp": "2026-01-01T12:04:00.000Z", "level": "error", "msg": "order 7 failed: timeout"},
        {"@timestamp": "2026-01-01T12:04:01.000Z", "log": "FATAL:  the database system is shutting down"},
        {"@timestamp": "2026-01-01T12:04:02.000Z", "msg": "", "log": "LOG:  checkpoint starting"},
    ]
    seen: list[dict] = []
    collector = opensearch(
        seen, hits, message_field=["msg", "log"], filter='kubernetes.pod_name:"$pod"', title="Логи пода"
    )
    (ev,) = asyncio.run(collector.collect(alert(pod="postgres-0"), START, END))
    assert ev.title == "Логи пода"
    for text in ("order 7 failed: timeout", "the database system is shutting down", "checkpoint starting"):
        assert text in ev.text
    query = seen[0]["query"]["bool"]["filter"]
    assert query[1] == {"query_string": {"query": 'kubernetes.pod_name:"postgres-0"'}}
    assert query[0]["range"]["@timestamp"]["gte"] == START.isoformat()


def test_opensearch_source_is_skipped_when_the_alert_lacks_its_label():
    seen: list[dict] = []
    collector = opensearch(seen, [], filter='kubernetes.pod_name:"$pod"')
    assert asyncio.run(collector.collect(alert(job="gateway"), START, END)) == []
    assert seen == []


def test_opensearch_with_no_lines_still_says_so():
    (ev,) = asyncio.run(opensearch([], [], filter="*").collect(alert(), START, END))
    assert "Всего строк за окно: 0" in ev.text and "строк нет" in ev.text

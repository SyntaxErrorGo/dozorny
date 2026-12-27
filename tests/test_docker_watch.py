"""Присмотр за контейнерами через Docker: по чему поднимается тревога и по чему нет."""

import asyncio
from datetime import UTC, datetime, timedelta

import httpx
from conftest import make_worker

from dozorny import config, wiring
from dozorny.adapters.collect.docker import DockerAlerts
from dozorny.adapters.store.sqlite import SQLiteStore
from dozorny.core.poller import poll_once


def ago(minutes: float) -> str:
    return (datetime.now(UTC) - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%S.000000Z")


def box(name, state="running", **inspected):
    labels = {"com.docker.compose.project": "stand", "com.docker.compose.service": name}
    return {"Id": name, "Names": [f"/stand-{name}-1"], "Image": name, "State": state, "Labels": labels}, inspected


def watch(*boxes):
    listed = [b[0] for b in boxes]
    details = {b[0]["Id"]: b[1] for b in boxes}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/containers/json":
            return httpx.Response(200, json=listed)
        return httpx.Response(200, json=details[request.url.path.split("/")[2]])

    return DockerAlerts("http://proxy:2375", transport=httpx.MockTransport(handler))


def exited(code, minutes=2.0, oom=False):
    return {"State": {"Status": "exited", "ExitCode": code, "OOMKilled": oom, "FinishedAt": ago(minutes)}}


def test_alarm_is_raised_only_for_what_broke_by_itself():
    feed = watch(
        box("ok", **{"State": {"Status": "running", "StartedAt": ago(300)}}),
        box("stopped", "exited", **exited(0)),  # остановили командой: это не авария
        box("killed", "exited", **exited(137)),  # docker stop по таймауту, тоже чьё-то решение
        box("old", "exited", **exited(1, minutes=600)),  # упал давно: при первом запуске такие не поднимаем
        box("crashed", "exited", **exited(1)),
        box("fat", "exited", **exited(137, oom=True)),
        box("loop", **{"State": {"Status": "running", "StartedAt": ago(1)}, "RestartCount": 5}),
        box("sick", **{"State": {"Status": "running", "StartedAt": ago(90), "Health": {"Status": "unhealthy"}}}),
    )
    alerts = {a.labels["service"]: a for a in asyncio.run(feed.firing())}
    assert set(alerts) == {"crashed", "fat", "loop", "sick"}
    assert alerts["fat"].name == "Контейнер убит за превышение памяти"
    assert alerts["fat"].labels["severity"] == "critical" and alerts["fat"].labels["project"] == "stand"
    assert alerts["crashed"].name == "Контейнер упал с ошибкой"
    assert alerts["crashed"].fingerprint == "docker:stand-crashed-1"
    assert (
        alerts["loop"].name == "Контейнер перезапускается по кругу" and alerts["sick"].labels["severity"] == "warning"
    )
    assert "OOMKilled" in alerts["fat"].annotations["summary"]


def test_fallen_container_is_investigated_once_and_without_prometheus():
    store = SQLiteStore(":memory:")
    worker = make_worker(store)
    feed = watch(box("db", "exited", **exited(1)))
    offered: set = set()
    assert asyncio.run(poll_once(feed, worker, offered)) == 1
    assert asyncio.run(poll_once(feed, worker, offered)) == 0  # контейнер всё ещё лежит, второй раз не берём
    asyncio.run(worker.run_once())
    (item,) = store.recent(10)
    assert item["alert_name"] == "Контейнер упал с ошибкой" and item["labels"]["service"] == "db"
    assert asyncio.run(poll_once(feed, worker, set())) == 0  # и после перезапуска dozorny тоже


def test_docker_address_turns_the_watch_on():
    given = config.from_addresses({"prometheus": "http://prom:9090", "docker": "http://proxy:2375"})
    cfg = config.Config.model_validate({**given, "origin": "env"})
    assert [p.type for p in cfg.intake.poll] == ["prometheus", "docker"]
    assert [type(f).__name__ for f, _ in wiring.build_feeds(cfg)] == ["PrometheusAlerts", "DockerAlerts"]


def test_container_that_keeps_crashing_and_restarting_is_one_trouble_not_many():
    store = SQLiteStore(":memory:")
    worker = make_worker(store)
    worker.cooldown = timedelta(0)  # даже без паузы между повторами второго расследования быть не должно
    state = {"box": box("bot", "exited", **{**exited(1), "RestartCount": 4})}

    def handler(request: httpx.Request) -> httpx.Response:
        listed, detail = state["box"]
        return httpx.Response(200, json=[listed] if request.url.path == "/containers/json" else detail)

    feed = DockerAlerts("http://proxy:2375", transport=httpx.MockTransport(handler))
    offered: set = set()
    (first,) = asyncio.run(feed.firing())
    assert asyncio.run(poll_once(feed, worker, offered)) == 1
    asyncio.run(worker.run_once())
    # круг пошёл дальше: контейнер снова поднялся, потом снова упал. Имя беды и её начало те же
    for step in (
        box("bot", **{"State": {"Status": "running", "StartedAt": ago(0.5)}, "RestartCount": 5}),
        box("bot", "exited", **{**exited(1, minutes=0.2), "RestartCount": 5}),
        box("bot", **{"State": {"Status": "running", "StartedAt": ago(0.1)}, "RestartCount": 6}),
    ):
        state["box"] = step
        assert asyncio.run(poll_once(feed, worker, offered)) == 0
    (item,) = store.recent(10)
    assert item["alert_name"] == "Контейнер перезапускается по кругу"

    # контейнер починили и он долго работает, потом упал снова: это уже новая беда
    state["box"] = box("bot", **{"State": {"Status": "running", "StartedAt": ago(120)}, "RestartCount": 6})
    assert asyncio.run(poll_once(feed, worker, offered)) == 0
    state["box"] = box("bot", "exited", **exited(1, minutes=0.1))
    (again,) = asyncio.run(feed.firing())
    assert again.starts_at > first.starts_at and again.name == "Контейнер упал с ошибкой"  # отсчёт начался заново

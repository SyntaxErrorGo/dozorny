"""Веб-интерфейс: вход, страницы на настоящих данных, оценка, защита от вредного текста в логах."""

import asyncio
import json

from conftest import GOOD_ANSWER, FakeReasoner, make_alert, make_worker
from fastapi.testclient import TestClient

from dozorny.adapters.intake.alertmanager import AlertmanagerIntake
from dozorny.adapters.store.sqlite import SQLiteStore
from dozorny.api.app import create_app
from dozorny.core.models import Evidence
from dozorny.core.sysmap import Component, SystemMap
from dozorny.wiring import Deps


def make(token="s3cret", **worker_args):
    worker = make_worker(SQLiteStore(":memory:"), **worker_args)
    app = create_app(Deps(intakes={"alertmanager": AlertmanagerIntake()}, worker=worker, token=token))
    return app, worker


def investigate(worker, **alert_args):
    worker.submit(make_alert(**alert_args))
    asyncio.run(worker.run_once())


def sign_in(client):
    r = client.post("/login", content="token=s3cret", follow_redirects=False)
    assert r.status_code == 303 and "httponly" in r.headers["set-cookie"].lower()


def test_pages_are_closed_until_the_secret_is_entered():
    app, worker = make()
    investigate(worker)
    with TestClient(app) as client:
        for path in ("/", "/investigations/1", "/map"):
            r = client.get(path, follow_redirects=False)
            assert r.status_code == 303 and r.headers["location"] == "/login"
        assert (
            client.post("/investigations/1/feedback", content="verdict=wrong", follow_redirects=False).status_code
            == 303
        )
        assert worker.store.get(1)["feedback"] == []
        wrong = client.post("/login", content="token=nope", follow_redirects=False)
        assert wrong.status_code == 401 and "Секрет не подошёл" in wrong.text and "set-cookie" not in wrong.headers
        sign_in(client)
        assert client.get("/").status_code == 200
        assert "s3cret" not in client.cookies.get("dozorny_session")  # в cookie лежит не сам секрет
        client.post("/logout")
        assert client.get("/", follow_redirects=False).status_code == 303


def test_feed_and_investigation_show_the_verdict_of_the_verifier():
    app, worker = make()
    investigate(worker)
    with TestClient(app) as client:
        sign_in(client)
        feed = client.get("/").text
        assert "ShopHighErrorRate" in feed and "Сервис не может подключиться к базе." in feed
        assert "1 ✓" in feed and "1 ✗" in feed and "не оценено" in feed

        page = client.get("/investigations/1")
        assert page.headers["content-security-policy"].startswith("default-src 'self'")
        text = page.text
        assert '<li class="yes">' in text and '<li class="no">' in text
        assert "цитаты нет в собранных данных" in text
        assert 'data-copy="docker compose logs db"' in text  # проверка из плейбука с кнопкой копирования
        assert "Собранные данные" in text and "OperationalError" in text
        assert "supersecret" not in text


def test_rating_from_the_page_is_saved_and_shown():
    app, worker = make()
    investigate(worker)
    with TestClient(app) as client:
        sign_in(client)
        body = "verdict=partial&comment=%D0%B1%D1%8B%D0%BB+%D0%B4%D0%B8%D1%81%D0%BA"
        r = client.post("/investigations/1/feedback", content=body, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/investigations/1"
        assert worker.store.get(1)["feedback"][0]["comment"] == "был диск"
        assert "частично" in client.get("/investigations/1").text and "частично" in client.get("/").text
        client.post("/investigations/1/feedback", content="verdict=hacked")
        assert len(worker.store.get(1)["feedback"]) == 1


def test_text_from_logs_and_from_the_model_cannot_inject_markup():
    class Hostile:
        name = "fake"

        async def collect(self, alert, start, end):
            return [
                Evidence(
                    "fake", "Логи <img src=x onerror=alert(1)>", "line <script>alert(2)</script> end", {"lines": 1}
                )
            ]

    answer = {
        **GOOD_ANSWER,
        "cause": "<script>alert(3)</script>",
        "evidence": [{"claim": "<b>x</b>", "quote": '"><svg onload=alert(4)>'}],
    }
    app, worker = make(collectors=[Hostile()], reasoner=FakeReasoner(json.dumps(answer)))
    investigate(worker)
    with TestClient(app) as client:
        sign_in(client)
        for path in ("/", "/investigations/1"):
            text = client.get(path).text
            assert "<script>alert" not in text and "<svg" not in text and "<img src=x" not in text
            assert "&lt;script&gt;alert(3)&lt;/script&gt;" in text


def test_state_is_explained_when_there_is_no_conclusion():
    app, worker = make(reasoner=FakeReasoner(fail=True))
    investigate(worker)
    with TestClient(app) as client:
        sign_in(client)
        page = client.get("/investigations/1").text
        assert "Модель не ответила" in page and "Собранные данные" in page and "OperationalError" in page
        assert "Модель не ответила" in client.get("/").text
        assert client.get("/investigations/99").status_code == 404


def test_every_state_without_a_conclusion_has_a_name_and_a_hint():
    from dozorny.api.ui import _state

    assert _state({"status": "queued"})[0] == "Ждёт очереди"
    assert _state({"status": "running"})[0] == "Расследуется"
    assert _state({"status": "failed"})[0] == "Расследование упало"
    assert _state({"status": "done", "result": "unparsed"})[0] == "Модель ответила не в том формате"
    assert _state({"status": "done", "result": "no_data"})[0] == "Данных нет"
    assert all(hint for _, hint in map(_state, [{"status": s} for s in ("queued", "running", "failed")]))


def test_map_page_and_empty_states():
    app, worker = make()
    with TestClient(app) as client:
        sign_in(client)
        assert "Расследований пока нет" in client.get("/").text
        assert "Карты пока нет" in client.get("/map").text
        now = worker._clock()
        system = SystemMap(now, ["shop"], [Component("shop", "gateway", "Deployment", 2, depends_on=["orders"])])
        worker.store.save_map(system.to_json(), now)
        page = client.get("/map").text
        assert "gateway" in page and "orders" in page and "не опрашивается" in page


def test_without_a_secret_the_interface_is_open():
    app, worker = make(token="")
    investigate(worker)
    with TestClient(app) as client:
        assert client.get("/").status_code == 200
        assert "Выйти" not in client.get("/").text
        assert client.get("/static/ui.css").status_code == 200

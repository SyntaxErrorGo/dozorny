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
        # одна цитата из двух выдумана: на карточке это сказано словами, без знаков, которые надо расшифровывать
        assert "Есть сомнения" in feed and "Подтверждено данными: 1 из 2" in feed
        assert "Уверенность: высокая" in feed and "Оценка: не оценено" in feed

        page = client.get("/investigations/1")
        assert page.headers["content-security-policy"].startswith("default-src 'self'")
        text = page.text
        assert '<li class="yes">' in text and '<li class="no">' in text
        assert "цитаты нет в собранных данных" in text
        assert 'data-copy="docker compose logs db"' in text  # проверка из плейбука с кнопкой копирования
        assert "Собранные данные" in text and "OperationalError" in text
        assert "supersecret" not in text
        # насколько верить выводу, сказано словами, а отладка самого dozorny свёрнута в один раздел в самом низу
        assert "Насколько верить" in text and "Проверь сам" in text and "нашлись не все цитаты: 1 из 2" in text
        assert text.index("На чём основан вывод") < text.index('<details id="inside">')
        assert text.index('<details id="inside">') < text.index("Что получила модель")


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
            assert "<script>alert" not in text and "<svg onload" not in text and "<img src=x" not in text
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


def test_page_shows_the_path_of_the_investigation_and_the_talk_with_the_model():
    app, worker = make()
    investigate(worker)
    with TestClient(app) as client:
        sign_in(client)
        text = client.get("/investigations/1").text
        assert "Как шло расследование" in text
        for step in ("Алерт принят", "Ожидание", "Сбор и сжатие данных", "Маскирование", "Модель", "Проверка ответа"):
            assert step in text
        assert "ответили все источники: 1" in text and "fake-model" in text and "токены 100+20" in text
        assert "цитат найдено в данных: 1 из 2" in text  # одна цитата выдумана, шаг проверки это показывает
        # запрос к модели и её ответ целиком, оба после маскирования
        assert "Что получила модель" in text and "ДАННЫЕ (цитаты бери только отсюда)" in text
        assert "Что ответила модель" in text and "No space left on device" in text
        assert "supersecret" not in text
        saved = worker.store.get(1)
        assert "supersecret" not in saved["prompt"] and saved["answer"].startswith("{")


def test_path_points_at_the_step_that_failed():
    from conftest import BrokenCollector, FakeCollector

    app, worker = make(collectors=[FakeCollector(), BrokenCollector()], reasoner=FakeReasoner(fail=True))
    investigate(worker)
    with TestClient(app) as client:
        sign_in(client)
        text = client.get("/investigations/1").text
        assert "не ответило источников: 1 из 2" in text and "fake-model не ответила" in text
        assert "проверять нечего" in text
        # модель не ответила, но запрос к ней сохранён: по нему видно, что она должна была разобрать
        assert "Что получила модель" in text and "Что ответила модель" not in text


def test_secret_in_the_answer_of_the_model_is_masked_before_it_is_saved():
    leaky = {**GOOD_ANSWER, "cause": "В конфиге пароль password=hunter2hunter2"}
    _, worker = make(reasoner=FakeReasoner(json.dumps(leaky, ensure_ascii=False)))
    investigate(worker)
    assert "hunter2hunter2" not in worker.store.get(1)["answer"]


def test_feed_has_a_summary_and_can_be_narrowed_to_what_needs_a_look():
    app, worker = make()
    investigate(worker, fingerprint="a")  # одна цитата из двух выдумана
    worker.reasoner = FakeReasoner(fail=True)
    investigate(worker, fingerprint="b")  # без вывода
    with TestClient(app) as client:
        sign_in(client)
        feed = client.get("/").text
        assert "data-live" in feed  # лента обновляется сама
        assert "<dt>Расследований</dt><dd>2</dd>" in feed and "<dt>С выводом</dt><dd>1</dd>" in feed
        assert "<dt>Доказательств подтверждено</dt><dd>1 из 2</dd>" in feed
        assert "<dt>Оценено людьми</dt><dd>0</dd>" in feed
        assert 'data-mood="watch"' in feed and "Сейчас тихо" in feed  # сейчас никто не разбирается

        silent = client.get("/?show=silent").text
        assert "Модель не ответила" in silent and "Сервис не может подключиться к базе." not in silent
        doubt = client.get("/?show=doubt").text
        assert "Сервис не может подключиться к базе." in doubt and "Модель не ответила" not in doubt

        client.post("/investigations/1/feedback", content="verdict=wrong")
        rated = client.get("/").text
        assert "<dt>Оценено людьми</dt><dd>1</dd>" in rated and "Оценка: неверно" in rated
        assert "Под этот отбор ничего не попало" in client.get("/?show=unrated").text
        assert "Сервис не может подключиться к базе." in client.get("/?show=wrong").text
        assert client.get("/?show=<script>").status_code == 200  # незнакомый отбор это просто вся лента


def test_unfinished_investigation_page_refreshes_itself_and_finished_one_does_not():
    app, worker = make()
    worker.submit(make_alert())
    client = TestClient(app)  # без запуска сервиса: иначе фоновый разбор закончится раньше, чем откроется страница
    sign_in(client)
    waiting = client.get("/investigations/1").text
    assert "<main data-live>" in waiting and "Страница обновится сама" in waiting
    busy = client.get("/").text
    assert 'data-mood="busy"' in busy and "Сейчас разбирается №1" in busy and "Разбирается" in busy
    asyncio.run(worker.run_once())
    done = client.get("/investigations/1").text
    assert "<main>" in done and "data-live" not in done


def test_alert_is_named_by_its_description_and_feed_can_be_searched():
    app, worker = make()
    worker.submit(make_alert(annotations={"summary": "Больше 20% запросов заканчиваются ошибкой"}))
    asyncio.run(worker.run_once())
    client = TestClient(app)
    sign_in(client)
    feed = client.get("/").text
    # человеку показано описание из мониторинга, имя правила осталось в подсказке
    assert "Больше 20% запросов заканчиваются ошибкой" in feed and "Правило в мониторинге: ShopHighErrorRate" in feed
    page = client.get("/investigations/1").text
    assert "<h1>Больше 20% запросов заканчиваются ошибкой</h1>" in page
    assert 'data-copy="job=shop"' in page and 'data-copy="ShopHighErrorRate"' in page  # метки копируются по клику

    for query in ("запросов ошибкой", "SHOP", "подключиться к базе"):  # по описанию, по метке, по причине
        assert "Сервис не может подключиться к базе." in client.get("/", params={"q": query}).text
    nothing = client.get("/", params={"q": "kafka"}).text
    assert "ничего не нашлось" in nothing and "Сервис не может подключиться к базе." not in nothing


def test_feed_shows_severity_and_can_put_the_most_important_first():
    from datetime import UTC, datetime

    from dozorny.core.models import Alert

    app, worker = make()
    for name, severity in (("Disk", "warning"), ("Db", "critical"), ("Noise", "")):
        labels = {"alertname": name, "job": name.lower(), **({"severity": severity} if severity else {})}
        worker.submit(Alert(name, "firing", labels, {}, datetime.now(UTC), name))
        asyncio.run(worker.run_once())
    client = TestClient(app)
    sign_in(client)
    feed = client.get("/").text
    assert "Критичный" in feed and "Средняя важность" in feed
    assert feed.index(">Noise") < feed.index(">Db") < feed.index(">Disk")  # по умолчанию свежие сверху
    ranked = client.get("/?sort=severity").text
    assert ranked.index(">Db") < ranked.index(">Disk") < ranked.index(">Noise")  # без важности в самом низу
    assert "Критичный" in client.get("/investigations/2").text


def test_map_page_and_empty_states():
    app, worker = make()
    with TestClient(app) as client:
        sign_in(client)
        assert "Пока смотреть не на что" in client.get("/").text
        assert "Карты пока нет" in client.get("/map").text
        now = worker._clock()
        parts = [
            Component("shop", "gateway", "Deployment", 2, depends_on=["orders"]),
            Component("shop", "orders", "Deployment", 1),
        ]
        worker.store.save_map(SystemMap(now, ["shop"], parts).to_json(), now)
        page = client.get("/map").text
        assert 'data-name="gateway"' in page and 'data-from="gateway" data-to="orders"' in page  # сервисы и стрелка
        assert "мониторинг его не опрашивает" in page
        service = client.get("/service", params={"ns": "shop", "name": "orders"}).text
        assert "<h1>orders</h1>" in service and "Кто обращается к нему" in service and ">gateway</a>" in service
        assert client.get("/service", params={"ns": "shop", "name": "nope"}, follow_redirects=False).status_code == 303


def test_journal_of_changes_is_a_window_that_scrolls_and_repeats_are_folded():
    """Сервис работает неделями, записей сотни. Страница под них не растягивается, а сосед-шумелка никого не прячет."""
    from datetime import timedelta

    app, worker = make()
    store, now = worker.store, worker._clock()
    parts = [Component("shop", "orders", "Deployment", 1), Component("shop", "bot", "Deployment", 1)]
    store.save_map(SystemMap(now, ["shop"], parts).to_json(), now)
    store.note_change(now - timedelta(hours=5), "shop", "orders", "сменился образ: orders:1 → orders:2")
    for minutes in range(240, 0, -1):  # бот падает и поднимается каждую минуту
        store.note_change(now - timedelta(minutes=minutes), "shop", "bot", "перезапущен")
    store.note_change(now - timedelta(seconds=30), "shop", "orders", "перезапущен")

    # отбор по сервису идёт в самом запросе: двести строк соседа не вытесняют единственную нужную
    mine = store.changes(now - timedelta(days=7), limit=200, service=("shop", "orders"))
    assert [r["text"] for r in mine] == ["сменился образ: orders:1 → orders:2", "перезапущен"]
    assert len(store.changes(now - timedelta(days=7), limit=200)) == 200

    with TestClient(app) as client:
        sign_in(client)
        page = client.get("/map").text
        assert 'class="journal" tabindex="0"' in page  # окно, которое листается, в том числе с клавиатуры
        assert page.count("<li><time") == 3 and "240 раз подряд" in page  # 242 записи легли в три строки
        assert page.index("<b>orders</b> перезапущен") < page.index("<b>bot</b> перезапущен")  # свежее сверху
        service = client.get("/service", params={"ns": "shop", "name": "orders"}).text
        assert "сменился образ: orders:1 → orders:2" in service and "раз подряд" not in service


def test_unknown_and_unmonitored_services_have_their_own_marks():
    """Раньше «остановлен» и «неизвестно» были одним серым кружком, а «без мониторинга» на схеме не было видно вовсе."""
    app, worker = make()
    now = worker._clock()
    parts = [
        Component("shop", "gateway", "Deployment", 2, depends_on=["orders"], metrics_jobs=["gateway"]),
        Component("shop", "orders", "в логах", depends_on=[]),
    ]
    worker.store.save_map(SystemMap(now, ["shop"], parts).to_json(), now)
    with TestClient(app) as client:
        sign_in(client)
        page = client.get("/map").text
    gateway = page[page.index('data-name="gateway"') : page.index('data-name="orders"')]
    orders = page[page.index('data-name="orders"') :]
    orders = orders[: orders.index("</a>")]
    assert 'data-state="unknown"' in orders and '<text class="ask"' in orders  # вопросительный знак вместо лампы
    assert 'href="#mark-blind"' in orders and "data-unwatched" in orders  # зачёркнутый глаз: мониторинг не смотрит
    assert "mark-blind" not in gateway and 'class="ask"' not in gateway  # у опрашиваемого сервиса знаков нет
    assert '<b class="lamp state-unknown">?</b> неизвестно' in page and "без мониторинга <i>1</i>" in page


def test_without_a_secret_the_interface_is_open():
    app, worker = make(token="")
    investigate(worker)
    with TestClient(app) as client:
        assert client.get("/").status_code == 200
        assert "Выйти" not in client.get("/").text
        assert client.get("/static/ui.css").status_code == 200

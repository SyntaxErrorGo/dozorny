"""Склейка алертов одной поломки в одно расследование и память о прошлых случаях."""

import asyncio
from datetime import UTC, datetime, timedelta

from conftest import FakeReasoner, MemoryNotifier, make_worker
from fastapi.testclient import TestClient

from dozorny.adapters.intake.zabbix import ZabbixIntake
from dozorny.adapters.store.sqlite import SQLiteStore
from dozorny.api.app import create_app
from dozorny.core.incident import PastCase, group_key, history_lines, merge_labels, related_evidence
from dozorny.core.models import Alert, Evidence
from dozorny.wiring import Deps

T0 = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
WAIT = timedelta(seconds=15)
BY = ("namespace", "service", "job", "host")


def alert(name, at=T0, fingerprint=None, **labels):
    return Alert(
        name, "firing", {"alertname": name, **labels}, {"summary": f"{name}: подробности"}, at, fingerprint or name
    )


ERRORS = alert(
    "Сервис отвечает ошибками", service="shop", host="shop", trigger_id="1", source="zabbix", severity="high"
)
DB_DOWN = alert(
    "База недоступна по сети",
    T0 + timedelta(seconds=3),
    service="shop",
    host="shop",
    trigger_id="2",
    source="zabbix",
    severity="high",
)
FROM_PROMETHEUS = alert(
    "ShopHighErrorRate", T0 - timedelta(seconds=10), service="shop", job="shop", severity="critical"
)
OTHER = alert("Диск заполнен", service="billing", host="billing-1")


class Spy:
    """Источник, который запоминает, с какими метками к нему пришли."""

    name = "spy"

    def __init__(self):
        self.labels: list[dict] = []

    async def collect(self, alert, start, end):
        self.labels.append(dict(alert.labels))
        return [Evidence("spy", "Логи", "x3 12:00:01..12:00:09\n    order 1 failed: connection to db refused")]


# --- правила ---


def test_group_key_is_the_first_listed_label_the_alert_has():
    assert group_key(ERRORS, BY) == "service=shop"
    assert group_key(alert("A", job="api", host="h1"), BY) == "job=api"
    assert group_key(alert("A", namespace="prod", service="shop"), BY) == "namespace=prod"
    assert group_key(alert("A", pod="p-1"), BY) is None
    assert group_key(ERRORS, ()) is None


def test_merged_labels_add_what_the_main_alert_lacks_and_never_override_it():
    merged = merge_labels(ERRORS, [FROM_PROMETHEUS, alert("B", service="other", pod="p-1")])
    assert merged.labels["job"] == "shop" and merged.labels["pod"] == "p-1"  # добавилось от соседей
    assert merged.labels["service"] == "shop" and merged.labels["trigger_id"] == "1"  # своё осталось
    assert merged.labels["alertname"] == "Сервис отвечает ошибками" and merged.labels["severity"] == "high"
    assert merged.name == ERRORS.name and merged.fingerprint == ERRORS.fingerprint
    assert "job" not in ERRORS.labels, "исходный алерт не меняется"


def test_related_alerts_become_a_piece_of_evidence_ordered_by_time():
    ev = related_evidence(ERRORS, [DB_DOWN, FROM_PROMETHEUS])
    assert ev.source == "dozorny" and ev.stats == {"alerts": 2}
    assert ev.text.splitlines() == [
        "11:59:50 ShopHighErrorRate [critical] (service=shop, job=shop), на 10 с раньше разбираемого",
        "    ShopHighErrorRate: подробности",
        "12:00:03 База недоступна по сети [high] (service=shop, host=shop), на 3 с позже разбираемого",
        "    База недоступна по сети: подробности",
    ]
    assert related_evidence(ERRORS, []) is None


def test_history_section_says_how_often_and_what_the_engineer_decided():
    cases = [
        PastCase(14, T0, "ok", "База остановлена.", "correct"),
        PastCase(9, T0 - timedelta(days=2), "llm_failed", None, None),
    ]
    assert history_lines(4, cases, 30) == [
        "Раньше по этому алерту (за 30 дн. он срабатывал 4 раза):",
        " №14, 01.01 12:00: База остановлена. Оценка дежурного: верно.",
        " №9, 30.12 12:00: вывода не было. Дежурный не оценил.",
        " и ещё 2 раньше",
        "",
    ]
    assert history_lines(0, [], 30) == []
    assert "срабатывал 1 раз)" in history_lines(1, cases[:1], 30)[0]
    assert "срабатывал 12 раз)" in history_lines(12, cases, 30)[0]


# --- очередь ---


def test_alert_waits_for_neighbours_before_it_is_taken(store):
    store.enqueue(ERRORS, T0, "service=shop")
    assert store.next_due() == T0
    assert store.claim(T0 + timedelta(seconds=5), WAIT) is None
    assert store.claim(T0 + timedelta(seconds=15), WAIT) is not None
    assert store.next_due() is None


def test_neighbours_with_the_same_key_join_the_first_alert_and_others_do_not(store):
    first = store.enqueue(ERRORS, T0, "service=shop")
    second = store.enqueue(DB_DOWN, T0 + timedelta(seconds=3), "service=shop")
    third = store.enqueue(OTHER, T0 + timedelta(seconds=4), "service=billing")
    loose = store.enqueue(alert("Без ключа"), T0 + timedelta(seconds=5), None)

    leader, main, related = store.claim(T0 + timedelta(seconds=20), WAIT)
    assert leader == first and main.name == ERRORS.name and [a.name for a in related] == [DB_DOWN.name]
    joined = store.get(second)
    assert (joined["status"], joined["result"], joined["merged_into"]) == ("done", "merged", first)
    assert [m["id"] for m in store.get(first)["merged"]] == [second]
    # чужой сервис и алерт без ключа разбираются сами по себе
    assert store.claim(T0 + timedelta(seconds=20), WAIT)[0] == third
    assert store.claim(T0 + timedelta(seconds=20), WAIT)[::2] == (loose, [])
    assert store.load(second) is None, "у присоединённого алерта нет своих данных для повторного разбора"


def test_neighbours_are_not_lost_when_the_service_restarts_mid_investigation(store):
    store.enqueue(ERRORS, T0, "service=shop")
    store.enqueue(DB_DOWN, T0, "service=shop")
    assert len(store.claim(T0 + WAIT, WAIT)[2]) == 1  # взяли в работу и упали
    assert store.recover(3, T0 + WAIT) == (1, 0)
    _, _, related = store.claim(T0 + WAIT, WAIT)
    assert [a.name for a in related] == [DB_DOWN.name]


# --- расследование ---


def run(store, clock, **overrides):
    args = dict(clock=lambda: clock[0], group_wait=WAIT, group_by=BY, cooldown=timedelta(minutes=2))
    args.update(overrides)
    worker = make_worker(store, **args)
    return worker


def test_two_alerts_of_one_failure_give_one_report(store):
    clock = [T0]
    spy, out, model = Spy(), MemoryNotifier(), FakeReasoner()
    worker = run(store, clock, collectors=[spy], notifiers=[out], reasoner=model)
    assert worker.submit(FROM_PROMETHEUS) == "accepted"
    clock[0] = T0 + timedelta(seconds=3)
    assert worker.submit(ERRORS) == "accepted"

    assert asyncio.run(worker.run_once()) is False, "рано: соседи ещё могут прийти"
    clock[0] = T0 + timedelta(seconds=16)
    assert asyncio.run(worker.run_once()) is True
    assert asyncio.run(worker.run_once()) is False, "второй алерт своего расследования не получает"

    assert len(out.sent) == 1 and out.sent[0][0] == "ShopHighErrorRate"
    # данные собирались с метками обоих алертов: job от Alertmanager, host от Zabbix
    assert spy.labels[0]["job"] == "shop" and spy.labels[0]["host"] == "shop"
    assert spy.labels[0]["alertname"] == "ShopHighErrorRate"
    # сосед попал в данные, которые видит модель, и на него можно сослаться цитатой
    prompt = model.prompts[0].text
    assert "=== Другие алерты того же инцидента (время в UTC) ===" in prompt
    assert "12:00:00 Сервис отвечает ошибками [high] (service=shop, host=shop), на 10 с позже разбираемого" in prompt
    assert store.get(1)["evidence"][0]["source"] == "dozorny"


def test_grouping_is_off_when_no_wait_is_configured(store):
    out = MemoryNotifier()
    worker = make_worker(store, notifiers=[out], clock=lambda: T0)
    worker.submit(ERRORS)
    worker.submit(DB_DOWN)
    assert asyncio.run(worker.run_once()) and asyncio.run(worker.run_once())
    assert len(out.sent) == 2 and store.get(2)["merged_into"] is None


def test_report_remembers_what_happened_with_this_alert_before(store):
    clock = [T0]
    out = MemoryNotifier()
    worker = run(store, clock, notifiers=[out])
    worker.submit(ERRORS)
    worker.submit(DB_DOWN)
    clock[0] = T0 + WAIT
    asyncio.run(worker.run_once())
    assert "Раньше по этому алерту" not in out.sent[0][1]
    store.add_feedback(1, "correct", "", "", clock[0])

    clock[0] = T0 + timedelta(hours=2)
    again = alert(DB_DOWN.name, clock[0], fingerprint=DB_DOWN.fingerprint, **{"service": "shop", "host": "shop"})
    worker.submit(again)
    clock[0] += WAIT
    asyncio.run(worker.run_once())
    report = out.sent[1][1]
    # в прошлый раз этот алерт был разобран внутри расследования №1: причина и оценка берутся оттуда
    assert "Раньше по этому алерту (за 30 дн. он срабатывал 1 раз):" in report
    assert " №1, 01.01 12:00: Сервис не может подключиться к базе. Оценка дежурного: верно." in report
    assert report.index("Раньше по этому алерту") < report.index("Собрано:")


def test_history_ignores_other_alerts_and_cases_older_than_a_month(store):
    clock = [T0]
    worker = run(store, clock, group_wait=timedelta(0))
    for at in (T0 - timedelta(days=40), T0 - timedelta(days=3), T0 - timedelta(days=1)):
        store.enqueue(alert(ERRORS.name, at, service="shop"), at)
        asyncio.run(worker.run_once())
    store.enqueue(OTHER, T0)
    asyncio.run(worker.run_once())
    total, cases = store.history(ERRORS.fingerprint, 99, T0 - timedelta(days=30), 1)
    assert total == 2 and [c["id"] for c in cases] == [3]


# --- интерфейс ---


def test_pages_show_which_alerts_were_investigated_together_and_past_cases():
    store = SQLiteStore(":memory:")
    worker = make_worker(store, group_wait=timedelta(seconds=1), group_by=BY)
    past = datetime.now(UTC) - timedelta(minutes=30)
    store.enqueue(alert(ERRORS.name, past, service="shop"), past, "service=shop")
    store.enqueue(alert(DB_DOWN.name, past, service="shop"), past, "service=shop")
    asyncio.run(worker.run_once())
    store.add_feedback(1, "correct", "", "", past)
    store.enqueue(alert(ERRORS.name, service="shop"), past + timedelta(minutes=20), "service=shop")
    asyncio.run(worker.run_once())

    app = create_app(Deps(intakes={"zabbix": ZabbixIntake()}, worker=worker, token="s3cret"))
    with TestClient(app) as client:
        client.post("/login", content="token=s3cret", follow_redirects=False)
        feed = client.get("/").text
        # соседний алерт показан внутри своего расследования, отдельной строки у него нет
        assert "Та же поломка: База недоступна по сети" in feed and 'href="/investigations/2"' not in feed

        leader = client.get("/investigations/1").text
        assert "Вместе с ним загорелись и разобраны здесь же:" in leader
        assert '<a href="/investigations/2">База недоступна по сети</a>' in leader

        joined = client.get("/investigations/2").text
        assert 'Разобран вместе с <a href="/investigations/1">расследованием №1</a>' in joined
        assert "Причина названа верно?" not in joined, "оценивать нечего, отчёт один на всю поломку"

        repeat = client.get("/investigations/3").text
        assert "Раньше по этому алерту" in repeat and "За 30 дней он срабатывал 1 раз." in repeat
        assert '<a href="/investigations/1">№1</a>' in repeat and "верно" in repeat
        assert (
            client.get("/api/investigations/2", headers={"Authorization": "Bearer s3cret"}).json()["merged_into"] == 1
        )


# --- опоздавший алерт ---

JOIN = timedelta(minutes=2)


def test_alert_that_is_late_for_a_running_investigation_joins_it_with_a_short_note(store):
    clock = [T0]
    out, model = MemoryNotifier(), FakeReasoner()
    worker = run(store, clock, notifiers=[out], reasoner=model, group_join=JOIN)
    assert worker.submit(ERRORS) == "accepted"
    clock[0] = T0 + WAIT
    asyncio.run(worker.run_once())  # разбор ушёл, сосед прийти не успел
    assert len(out.sent) == 1

    clock[0] = T0 + timedelta(seconds=28)
    late = alert(DB_DOWN.name, T0 + timedelta(seconds=13), service="shop", host="shop", severity="high")
    assert worker.submit(late) == "joined"
    assert asyncio.run(worker.run_once()) is True
    assert asyncio.run(worker.run_once()) is False

    assert len(model.prompts) == 1, "модель второй раз не вызывалась"
    title, note = out.sent[1]
    assert title == DB_DOWN.name
    assert note.splitlines() == [
        "К расследованию №1 добавился алерт База недоступна по сети (service=shop, host=shop)",
        "Загорелся в 12:00:13 UTC, через 13 с после «Сервис отвечает ошибками».",
        "Похоже на ту же поломку: совпало service=shop. Отдельного разбора не будет. Отчёт по нему уже отправлен.",
        "В сам разбор этот алерт не вошёл: данные собирались до него. Если это другая проблема, проверь её сам.",
    ]
    joined = store.get(2)
    assert (joined["status"], joined["result"], joined["merged_into"]) == ("done", "merged", 1)
    assert [m["id"] for m in store.get(1)["merged"]] == [2]


def test_late_alert_gets_its_own_investigation_when_the_join_window_has_passed_or_is_off(store):
    clock = [T0]
    out = MemoryNotifier()
    worker = run(store, clock, notifiers=[out], group_join=JOIN)
    worker.submit(ERRORS)
    clock[0] = T0 + WAIT
    asyncio.run(worker.run_once())

    clock[0] = T0 + timedelta(minutes=3)  # разбор начался три минуты назад, это уже отдельная история
    assert worker.submit(alert(DB_DOWN.name, clock[0], service="shop")) == "accepted"
    clock[0] += WAIT
    asyncio.run(worker.run_once())
    assert store.get(2)["merged_into"] is None and "Вероятная причина" in out.sent[1][1]

    off = run(store, clock, notifiers=[out], group_join=timedelta(0))
    assert off.submit(alert("Третий", clock[0], service="shop")) == "accepted"


def test_alert_of_another_service_never_joins(store):
    clock = [T0]
    worker = run(store, clock, group_join=JOIN)
    worker.submit(ERRORS)
    clock[0] = T0 + WAIT
    asyncio.run(worker.run_once())
    assert worker.submit(OTHER) == "accepted"
    assert worker.submit(alert("Без ключа", pod="p-1")) == "accepted"


def test_late_alert_survives_a_restart_and_does_not_block_the_queue(store, tmp_path):
    clock = [T0]
    worker = run(store, clock, group_join=JOIN)
    worker.submit(ERRORS)
    clock[0] = T0 + WAIT
    asyncio.run(worker.run_once())
    worker.submit(alert(DB_DOWN.name, clock[0], service="shop"))  # записан в базу, сообщение не отправлено
    worker.submit(OTHER)

    out = MemoryNotifier()
    reopened = SQLiteStore(str(tmp_path / "dozorny.db"))
    again = run(reopened, clock, notifiers=[out], group_join=JOIN)
    assert asyncio.run(again.run_once()) is True
    assert "К расследованию №1 добавился алерт" in out.sent[0][1]
    assert reopened.next_due() is not None, "чужой алерт ждёт своей очереди, опоздавший его не задержал"
    clock[0] += WAIT
    assert asyncio.run(again.run_once()) is True and reopened.get(3)["merged_into"] is None

import asyncio
import sqlite3
from datetime import UTC, datetime, timedelta

from conftest import BrokenNotifier, FakeReasoner, MemoryNotifier, make_alert, make_worker

from dozorny.adapters.store.sqlite import SQLiteStore

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


def test_migrations_apply_once_and_reopening_keeps_data(tmp_path):
    path = str(tmp_path / "a" / "b" / "dozorny.db")
    first = SQLiteStore(path)
    first.enqueue(make_alert(), NOW)
    first.close()
    second = SQLiteStore(path)
    assert second.migrate() == 3  # номер последней миграции
    assert len(second.recent(10)) == 1
    assert second._db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


def test_queue_is_first_in_first_out_and_claim_is_exclusive(store):
    a, b = store.enqueue(make_alert("a"), NOW), store.enqueue(make_alert("b"), NOW)
    assert store.claim(NOW)[0] == a
    assert store.claim(NOW)[0] == b
    assert store.claim(NOW) is None


def test_worker_saves_everything_and_notifies(store):
    out = MemoryNotifier()
    worker = make_worker(store, notifiers=[BrokenNotifier(), out])
    assert worker.submit(make_alert(annotations={"summary": "смотри password=hunter2"})) == "accepted"
    assert asyncio.run(worker.run_once()) is True
    assert asyncio.run(worker.run_once()) is False

    ((title, text),) = out.sent  # сломанный канал не помешал рабочему
    assert title == "ShopHighErrorRate" and "Расследование №1" in text

    item = store.get(1)
    assert item["status"] == "done" and item["result"] == "ok" and item["attempts"] == 1
    assert item["playbook"] == "shop" and item["model"] == "fake-model" and item["prompt_version"] == "diagnose.v3"
    assert item["diagnosis"]["evidence"][0]["verified"] is True
    assert item["report"] == text
    assert [e["source"] for e in item["evidence"]] == ["fake"]
    assert item["checks"] == [{"title": "Лог базы", "command": "docker compose logs db"}]
    (row,) = store.recent(10)
    assert row["cause"] == "Сервис не может подключиться к базе." and row["confidence"] == "high"
    assert (row["quotes_verified"], row["quotes_total"]) == (1, 2) and row["labels"]["job"] == "shop"


def test_nothing_unmasked_is_written_to_the_database(store, tmp_path):
    worker = make_worker(store)
    worker.submit(make_alert(annotations={"summary": "смотри password=hunter2"}))
    asyncio.run(worker.run_once())
    dump = "\n".join(sqlite3.connect(str(tmp_path / "dozorny.db")).iterdump())
    assert "hunter2" not in dump and "supersecret" not in dump
    assert "ShopHighErrorRate" in dump


def test_repeat_is_skipped_by_cooldown_even_after_restart(store, tmp_path):
    clock = [NOW]
    worker = make_worker(store, clock=lambda: clock[0])
    assert worker.submit(make_alert()) == "accepted"
    assert worker.submit(make_alert()) == "cooldown"
    assert worker.submit(make_alert(status="resolved")) == "resolved"

    restarted = make_worker(SQLiteStore(str(tmp_path / "dozorny.db")), clock=lambda: clock[0])
    assert restarted.submit(make_alert()) == "cooldown"
    clock[0] = NOW + timedelta(minutes=11)
    assert restarted.submit(make_alert()) == "accepted"


def test_alert_accepted_before_a_crash_is_investigated_after_restart(store, tmp_path):
    make_worker(store).submit(make_alert())
    assert store.claim(NOW) is not None  # сервис взял алерт в работу и умер

    out = MemoryNotifier()
    reopened = SQLiteStore(str(tmp_path / "dozorny.db"))
    worker = make_worker(reopened, notifiers=[out])
    assert reopened.recover(3, NOW) == (1, 0)
    assert asyncio.run(worker.run_once()) is True
    assert len(out.sent) == 1 and reopened.get(1)["attempts"] == 2


def test_alert_that_keeps_killing_the_service_is_dropped(store):
    store.enqueue(make_alert(), NOW)
    for _ in range(3):
        store.claim(NOW)
        requeued, dropped = store.recover(3, NOW)
    assert (requeued, dropped) == (0, 1)
    assert store.get(1)["status"] == "failed" and store.claim(NOW) is None


def test_bug_in_our_code_fails_one_investigation_but_not_the_queue(store):
    class Exploding(FakeReasoner):
        model = property(lambda self: 1 / 0)

    out = MemoryNotifier()
    worker = make_worker(store, notifiers=[out])
    worker.submit(make_alert("bad"))
    worker.submit(make_alert("good"))
    worker.reasoner = Exploding()
    assert asyncio.run(worker.run_once()) is True
    worker.reasoner = FakeReasoner()
    assert asyncio.run(worker.run_once()) is True
    assert store.get(1)["status"] == "failed" and "ZeroDivisionError" in store.get(1)["error"]
    assert store.get(2)["status"] == "done" and len(out.sent) == 1


def test_purge_removes_only_old_finished_investigations(store):
    worker = make_worker(store)
    worker.submit(make_alert("old"))
    asyncio.run(worker.run_once())
    store.enqueue(make_alert("queued"), NOW - timedelta(days=400))
    assert store.purge(datetime.now(UTC) + timedelta(days=1)) == 1
    assert store.get(1) is None and store.get(2)["status"] == "queued"
    assert store._db.execute("SELECT count(*) FROM evidence").fetchone()[0] == 0


def test_feedback_is_stored_and_shown_in_the_list(store):
    worker = make_worker(store)
    worker.submit(make_alert())
    asyncio.run(worker.run_once())
    assert store.add_feedback(1, "wrong", "причина была в диске", "ilya", NOW) is True
    assert store.add_feedback(99, "correct", "", "", NOW) is False
    assert store.get(1)["feedback"][0]["comment"] == "причина была в диске"
    assert store.recent(10)[0]["verdict"] == "wrong"


def test_worker_adds_the_system_map_to_what_the_model_sees(store):
    from dozorny.core.sysmap import Component, SystemMap

    system_map = SystemMap(
        NOW, ["shop"], [Component("shop", "worker", "Deployment", replicas=1, depends_on=["rabbitmq"])]
    )
    store.save_map(system_map.to_json(), NOW)
    assert store.latest_map()["namespaces"] == ["shop"]

    reasoner = FakeReasoner()
    worker = make_worker(store, reasoner=reasoner)
    labelled = make_alert()
    labelled.labels["namespace"] = "shop"
    worker.submit(labelled)
    worker.submit(make_alert("without-namespace"))
    asyncio.run(worker.run_once())
    asyncio.run(worker.run_once())
    with_map, without_map = (p.text for p in reasoner.prompts)
    assert "Карта системы, собрана автоматически" in with_map and "обращается к rabbitmq" in with_map
    assert with_map.index("Карта системы") < with_map.index("##### ДАННЫЕ")
    assert "Карта системы" not in without_map


def test_only_the_last_ten_maps_are_kept(store):
    for i in range(13):
        store.save_map({"namespaces": [str(i)]}, NOW)
    assert store.latest_map() == {"namespaces": ["12"]}
    assert store._db.execute("SELECT count(*) FROM system_maps").fetchone()[0] == 10

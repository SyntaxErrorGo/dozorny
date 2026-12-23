import asyncio
from datetime import UTC, datetime, timedelta

from conftest import PLAYBOOK, BrokenCollector, FakeCollector, FakeReasoner, make_alert

from dozorny.core.models import Alert, Check, Playbook, pick_playbook
from dozorny.core.pipeline import investigate, window_for
from dozorny.core.policy import decide

WINDOW = {"before": timedelta(minutes=10), "after": timedelta(minutes=2)}


def run(collectors, reasoner, playbooks=(PLAYBOOK,)):
    coro = investigate(make_alert(), collectors=collectors, reasoner=reasoner, playbooks=playbooks, **WINDOW)
    return asyncio.run(coro)


def test_report_shows_verified_and_unverified_quotes_and_playbook_commands():
    out = run([FakeCollector()], FakeReasoner())
    assert out.result == "ok" and out.playbook == "shop"
    assert " ✓ В логе ошибка подключения" in out.report
    assert " ✗ Диск переполнен" in out.report and "цитаты нет в собранных данных" in out.report
    assert "docker compose logs db" in out.report  # проверка №2, которую выбрала модель
    assert "docker compose ps db" not in out.report  # проверку №1 модель не выбирала
    assert "Уверенность: высокая" in out.report


def test_secret_never_reaches_the_model_or_the_report():
    reasoner = FakeReasoner()
    secret_playbook = Playbook("p", {}, "пароль базы password=topsecret", (Check("t", "psql"),))
    out = run([FakeCollector()], reasoner, playbooks=(secret_playbook,))
    sent = reasoner.prompts[0].text
    assert "supersecret" not in sent and "topsecret" not in sent
    assert "supersecret" not in out.report
    assert out.masked == 2


def test_model_is_asked_for_strict_json_and_sees_context_and_checks():
    reasoner = FakeReasoner()
    run([FakeCollector()], reasoner)
    assert reasoner.schemas[0]["required"][0] == "evidence"  # доказательства раньше вывода
    sent = reasoner.prompts[0].text
    assert "Сервис в docker compose" in sent and "2. Лог базы" in sent
    # справка идёт раньше данных, а самих команд в запросе нет: модель видит только названия проверок
    assert sent.index("СПРАВКА") < sent.index("ДАННЫЕ")
    assert sent.index("##### ДАННЫЕ") < sent.index("АЛЕРТ: ShopHighErrorRate")
    assert "docker compose logs db" not in sent


def test_without_playbook_report_has_no_commands_at_all():
    reasoner = FakeReasoner()
    out = run([FakeCollector()], reasoner, playbooks=())
    assert "Что проверить" not in out.report and "поле checks оставь пустым" in reasoner.prompts[0].text


def test_model_chose_nothing_valid_so_all_playbook_checks_are_shown():
    out = run([FakeCollector()], FakeReasoner('{"cause": "x", "evidence": [], "checks": [9], "confidence": "low"}'))
    assert "docker compose ps db" in out.report and "docker compose logs db" in out.report


def test_unparsed_answer_is_shown_as_is_with_the_raw_data():
    out = run([FakeCollector()], FakeReasoner("База упала, token=leak123 проверьте kubectl get pods"))
    assert out.result == "unparsed" and out.diagnosis is None
    assert "не в том формате" in out.report and "OperationalError" in out.report
    assert "leak123" not in out.report


def test_one_broken_source_does_not_stop_the_investigation():
    reasoner = FakeReasoner()
    out = run([BrokenCollector(), FakeCollector()], reasoner)
    assert out.result == "ok" and "недоступен" in reasoner.prompts[0].text


def test_when_model_is_down_report_carries_raw_evidence():
    out = run([FakeCollector()], FakeReasoner(fail=True))
    assert out.result == "llm_failed"
    assert "Модель не ответила" in out.report and "OperationalError" in out.report
    assert "#####" not in out.report and "цитаты бери" not in out.report  # служебные строки запроса человеку не нужны


def test_when_all_sources_fail_model_is_not_called():
    reasoner = FakeReasoner()
    out = run([BrokenCollector()], reasoner)
    assert out.result == "no_data" and reasoner.prompts == [] and "Ни один источник не ответил" in out.report


def test_no_fitting_source_is_explained_instead_of_calling_the_model():
    class Picky:
        name = "picky"

        async def collect(self, alert, start, end):
            return []

    reasoner = FakeReasoner()
    out = run([Picky()], reasoner)
    assert out.result == "no_data" and reasoner.prompts == []
    assert "нет ни одного подходящего запроса" in out.report


def test_window_never_ends_in_the_future():
    now = datetime(2026, 1, 1, 12, 0, 30, tzinfo=UTC)
    fired = Alert("A", "firing", {}, {}, datetime(2026, 1, 1, 12, 0, tzinfo=UTC), "f")
    start, end = window_for(fired, timedelta(minutes=10), timedelta(minutes=2), now=now)
    assert start == datetime(2026, 1, 1, 11, 50, tzinfo=UTC) and end == now


def test_first_matching_playbook_wins_and_empty_match_is_the_default():
    specific, default = Playbook("specific", {"job": "shop"}), Playbook("default")
    assert pick_playbook([specific, default], make_alert()).name == "specific"
    other = Alert("A", "firing", {"job": "billing"}, {}, datetime.now(UTC), "f")
    assert pick_playbook([specific, default], other).name == "default"
    assert pick_playbook([specific], other) is None


def test_saved_investigation_can_be_replayed_without_sources(store):
    from conftest import make_worker

    from dozorny.core.pipeline import reason

    worker = make_worker(store)
    worker.submit(make_alert())
    asyncio.run(worker.run_once())
    alert, evidence, start, end = store.load(1)
    again = FakeReasoner()
    out = asyncio.run(reason(alert, evidence, start=start, end=end, reasoner=again, playbooks=(PLAYBOOK,)))
    assert out.result == "ok" and "OperationalError" in again.prompts[0].text
    assert store.load(99) is None
    assert len(store.recent(10)) == 1  # повторный прогон ничего не записал


def test_cooldown_policy():
    now = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    ten = timedelta(minutes=10)
    assert decide(make_alert(), None, now, ten) == "accepted"
    assert decide(make_alert(), now - timedelta(minutes=9), now, ten) == "cooldown"
    assert decide(make_alert(), now - timedelta(minutes=11), now, ten) == "accepted"
    assert decide(make_alert(status="resolved"), None, now, ten) == "resolved"

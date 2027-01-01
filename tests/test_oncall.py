"""Дежурство: кнопка «Взял» под отчётом, кто взял, напоминания и эскалация, пока не взял никто."""

import asyncio
import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from conftest import MemoryNotifier, make_alert, make_worker
from fastapi.testclient import TestClient

from dozorny import config, wiring
from dozorny.adapters.intake.alertmanager import AlertmanagerIntake
from dozorny.adapters.notify.telegram import TelegramNotifier
from dozorny.adapters.store.sqlite import SQLiteStore
from dozorny.api.app import create_app
from dozorny.core import oncall
from dozorny.core.models import Press, Waiting
from dozorny.core.poller import poll_once
from dozorny.ports import Pager
from dozorny.wiring import Deps

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
TOKEN = "123:SECRET"


class FakePager:
    """Канал с кнопкой: помнит всё, что в него ушло, и отдаёт нажатия, которые ему подложили."""

    name = "chat"

    def __init__(self, fail=False):
        self.paged, self.sent, self.answers, self.reminded, self.told = [], [], [], [], []
        self.queue: list[Press] = []
        self.fail = fail

    async def send(self, title, text):
        self.sent.append(text)

    async def page(self, investigation_id, title, text):
        if self.fail:
            raise RuntimeError("chat is gone")
        self.paged.append(investigation_id)

    async def presses(self):
        found, self.queue = self.queue, []
        return found

    async def answer(self, press, popup, by="", announce=""):
        self.answers.append((popup, by, announce))

    async def taken(self, investigation_id, title, who):
        self.told.append((investigation_id, title, who))

    async def remind(self, waiting, escalate):
        if self.fail:
            raise RuntimeError("chat is gone")
        self.reminded.append(([w.investigation_id for w in waiting], escalate))


def investigated(pager, **worker_args):
    """Одно законченное расследование, отчёт по которому ушёл в канал в полдень."""
    store = SQLiteStore(":memory:")
    worker = make_worker(store, notifiers=[MemoryNotifier(), pager], clock=lambda: NOW, **worker_args)
    worker.submit(make_alert())
    asyncio.run(worker.run_once())
    return store, worker


# --- отчёт с кнопкой и кто взял ---


def test_report_goes_with_a_button_only_where_someone_can_press_it():
    pager = FakePager()
    assert isinstance(pager, Pager) and not isinstance(MemoryNotifier(), Pager)
    store, worker = investigated(pager)
    assert pager.paged == [1] and pager.sent == []  # отчёт ушёл один раз, с кнопкой
    assert len(worker.notifiers[0].sent) == 1  # обычный канал получил его как раньше
    assert store.get(1)["paged_at"] == NOW.isoformat() and store.get(1)["ack_by"] is None

    # канал с кнопкой не доставил отчёт: напоминать не о чем, отсчёт не идёт
    silent, _ = investigated(FakePager(fail=True))
    assert silent.get(1)["paged_at"] is None and silent.untaken() == []
    # канала с кнопкой нет вовсе
    plain = SQLiteStore(":memory:")
    lonely = make_worker(plain)
    lonely.submit(make_alert())
    asyncio.run(lonely.run_once())
    assert plain.get(1)["paged_at"] is None


def test_first_press_takes_the_investigation_and_the_second_learns_who_did():
    pager = FakePager()
    store, _ = investigated(pager)
    pager.queue = [Press(1, "  Илья\n Петров "), Press(1, "Оля"), Press(99, "Оля"), Press(1, "\x00")]
    assert asyncio.run(oncall.hear_once(store, pager, lambda: NOW + timedelta(minutes=3))) == 1
    first, second, missing, nameless = pager.answers
    assert first == (
        "Записал: расследование №1 за тобой.",
        "Илья Петров",
        "Расследование №1 (ShopHighErrorRate) взял Илья Петров.",
    )
    assert second == ("Уже взял Илья Петров.", "Илья Петров", "")  # на кнопке остаётся первый, чат не тревожим
    assert missing == nameless == ("Такого расследования уже нет.", "", "")
    item = store.get(1)
    assert (item["ack_by"], item["ack_via"]) == ("Илья Петров", "chat")
    assert item["ack_at"] == (NOW + timedelta(minutes=3)).isoformat()
    assert store.untaken() == []


# --- напоминания и эскалация ---


def test_nobody_took_it_so_dozorny_reminds_then_calls_the_seniors_then_stops():
    pager = FakePager()
    store, _ = investigated(pager)
    policy = oncall.Policy(remind_after=timedelta(minutes=10), max_reminders=3)

    def tick(minutes):
        return asyncio.run(oncall.remind_once(store, [pager], policy, NOW + timedelta(minutes=minutes)))

    assert tick(9) == 0 and pager.reminded == []  # рано
    assert tick(10) == 1 and pager.reminded == [([1], False)]  # первое напоминание тем же дежурным
    assert tick(11) == 0  # до следующего ещё десять минут, а не каждый круг
    assert tick(20) == 1 and pager.reminded[-1] == ([1], True)  # второе: зовём старших
    assert tick(30) == 1 and tick(40) == 0 and tick(400) == 0  # третье последнее, дальше это шум
    assert store.get(1)["reminders"] == 3

    # в тексте напоминания причина из разбора, а не одно имя правила
    (waiting, already) = oncall.due(store.untaken(), NOW + timedelta(minutes=40), oncall.Policy(max_reminders=9))[0]
    assert waiting == Waiting(1, "ShopHighErrorRate: Сервис не может подключиться к базе.", 40) and already == 3
    assert oncall.due(store.untaken(), NOW + timedelta(hours=1), oncall.Policy(max_reminders=0)) == []  # выключено


def test_reminder_that_reached_nobody_is_not_counted_and_taken_one_is_left_alone():
    broken = FakePager(fail=True)
    store, _ = investigated(FakePager())
    policy = oncall.Policy(remind_after=timedelta(minutes=10))
    later = NOW + timedelta(minutes=15)
    assert asyncio.run(oncall.remind_once(store, [broken], policy, later)) == 0
    assert store.get(1)["reminders"] == 0  # не дошло: попробуем на следующем круге
    assert asyncio.run(oncall.remind_once(store, [], policy, later)) == 0  # напоминать некуда

    assert oncall.take(store, 1, "Илья", "web", later)["fresh"] is True
    assert oncall.take(store, 1, "Оля", "web", later) == {
        "alert_name": "ShopHighErrorRate",
        "by": "Илья",
        "at": later.isoformat(),
        "via": "web",
        "fresh": False,
    }
    healthy = FakePager()
    assert asyncio.run(oncall.remind_once(store, [healthy], policy, later)) == 0 and healthy.reminded == []


def test_alert_that_went_out_by_itself_is_not_nagged_about():
    pager = FakePager()
    store, worker = investigated(pager)
    policy = oncall.Policy(remind_after=timedelta(minutes=10))
    # Alertmanager прислал «погас»
    assert worker.submit(make_alert(status="resolved")) == "resolved"
    assert store.get(1)["resolved_at"] == NOW.isoformat() and store.untaken() == []
    assert asyncio.run(oncall.remind_once(store, [pager], policy, NOW + timedelta(hours=1))) == 0

    # источник, который dozorny опрашивает сам, «погас» не присылает: алерт просто пропадает из ответа
    polled, watcher = investigated(FakePager(), cooldown=timedelta(0))

    class Feed:
        name = "feed"

        def __init__(self):
            self.firing_now = [make_alert()]

        async def firing(self):
            return self.firing_now

    feed, offered = Feed(), set()
    asyncio.run(poll_once(feed, watcher, offered))
    assert polled.get(1)["resolved_at"] is None and len(polled.untaken()) == 1  # горит: напоминать будем
    feed.firing_now = []
    asyncio.run(poll_once(feed, watcher, offered))
    assert polled.untaken() == [] and offered == set()


def test_listening_survives_a_channel_that_fails_and_picks_up_a_new_one(monkeypatch):
    """Каналы меняют на странице интеграций на ходу: цикл читает их список заново и не умирает от ошибки."""
    store, _ = investigated(FakePager())
    pager = FakePager()
    rounds = []

    class Flaky(FakePager):
        async def presses(self):
            raise RuntimeError("409")

    def pagers():
        rounds.append(1)
        if len(rounds) == 1:
            return []
        if len(rounds) == 2:
            return [Flaky()]
        if len(rounds) == 3:
            pager.queue = [Press(1, "Илья")]
            return [pager]
        raise asyncio.CancelledError

    async def no_sleep(_):
        return None

    monkeypatch.setattr(oncall.asyncio, "sleep", no_sleep)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(oncall.listen_forever(store, pagers, lambda: NOW))
    assert store.get(1)["ack_by"] == "Илья"


# --- Telegram ---


def telegram(replies=None, **kwargs):
    """Бот с подставным Telegram. calls: что бот отправил, по порядку."""
    calls: list[tuple[str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[1]
        calls.append((method, json.loads(request.content)))
        status, result = (replies or {}).get(method, (200, True))
        return httpx.Response(status, json={"ok": status == 200, "result": result, "description": "nope"})

    return TelegramNotifier(TOKEN, "-100", transport=httpx.MockTransport(handler), **kwargs), calls


def test_telegram_puts_the_button_under_the_last_part_of_the_report():
    bot, calls = telegram()
    asyncio.run(bot.page(7, "Алерт", "разбор " * 1000))  # длиннее одного сообщения
    assert [m for m, _ in calls] == ["sendMessage", "sendMessage"]
    assert "reply_markup" not in calls[0][1]
    assert calls[1][1]["reply_markup"] == {"inline_keyboard": [[{"text": "Взял", "callback_data": "ack:7"}]]}
    asyncio.run(bot.send("Алерт", "просто текст"))
    assert "reply_markup" not in calls[2][1]  # проверочное сообщение и короткие заметки идут без кнопки

    refused, _ = telegram({"sendMessage": (403, None)})
    with pytest.raises(RuntimeError) as err:
        asyncio.run(refused.page(7, "Алерт", "текст"))
    assert "403" in str(err.value) and "SECRET" not in str(err.value)  # токен бота в ошибку не попадает


def press_update(update_id, data, chat_id=-100, user=None):
    keyboard = [[{"text": "Взял", "callback_data": "ack:7"}]]
    return {
        "update_id": update_id,
        "callback_query": {
            "id": f"q{update_id}",
            "data": data,
            "from": user or {"id": 5, "first_name": "Илья", "last_name": "Петров", "username": "ilya"},
            "message": {"message_id": 40, "chat": {"id": chat_id}, "reply_markup": {"inline_keyboard": keyboard}},
        },
    }


def test_telegram_takes_presses_only_from_its_own_chats():
    updates = [
        press_update(10, "ack:7"),
        press_update(11, "ack:8", chat_id=-999),  # бота добавили в чужой чат
        press_update(12, "что-то чужое"),
        press_update(13, "ack:9", chat_id=-200, user={"id": 6, "username": "olga"}),  # чат старших
        {"update_id": 14, "message": {"text": "привет"}},
    ]
    bot, calls = telegram({"getUpdates": (200, updates)}, escalation_chat_id="-200")
    found = asyncio.run(bot.presses())
    assert [(p.investigation_id, p.who) for p in found] == [(7, "Илья Петров"), (9, "@olga")]
    assert calls[0] == ("getUpdates", {"offset": 0, "timeout": 25, "allowed_updates": ["callback_query"]})
    asyncio.run(bot.presses())
    assert calls[1][1]["offset"] == 15  # всё полученное подтверждено, второй раз не придёт

    # у бота включён вебхук или его обновления забирает другая программа
    busy, _ = telegram({"getUpdates": (409, None)})
    with pytest.raises(RuntimeError) as err:
        asyncio.run(busy.presses())
    assert "отдельного бота" in str(err.value) and "SECRET" not in str(err.value)


def test_telegram_answers_a_press_with_the_name_on_the_button_and_a_note_to_the_chat():
    bot, calls = telegram({"getUpdates": (200, [press_update(10, "ack:7")])})
    (press,) = asyncio.run(bot.presses())
    asyncio.run(bot.answer(press, "Записал.", by="Илья Петров", announce="Расследование №7 взял Илья Петров."))
    popup, button, note = calls[1:]
    assert popup == ("answerCallbackQuery", {"callback_query_id": "q10", "text": "Записал."})
    assert button[0] == "editMessageReplyMarkup" and button[1]["message_id"] == 40
    assert button[1]["reply_markup"] == {"inline_keyboard": [[{"text": "Взял: Илья Петров", "callback_data": "ack:7"}]]}
    assert note[1]["text"] == "Расследование №7 взял Илья Петров."
    assert note[1]["reply_parameters"] == {"message_id": 40, "allow_sending_without_reply": True}

    # нажатие устарело, всплывающий ответ Telegram уже не принимает: имя на кнопку всё равно ставим
    late, sent = telegram({"getUpdates": (200, [press_update(10, "ack:7")]), "answerCallbackQuery": (400, None)})
    (old,) = asyncio.run(late.presses())
    asyncio.run(late.answer(old, "Уже взял Илья.", by="Илья"))
    assert [m for m, _ in sent] == ["getUpdates", "answerCallbackQuery", "editMessageReplyMarkup"]


def test_telegram_reminder_lists_what_waits_and_goes_to_the_seniors_only_when_escalated():
    bot, calls = telegram(escalation_chat_id="-200")
    waiting = [Waiting(n, f"Алерт{n}: причина", 10 + n) for n in range(1, 11)]
    asyncio.run(bot.remind(waiting[:1], escalate=False))
    assert [c[1]["chat_id"] for c in calls] == ["-100"]
    assert calls[0][1]["text"] == "Никто не взял:\n№1 Алерт1: причина, ждёт 11 мин"
    assert calls[0][1]["reply_markup"]["inline_keyboard"] == [[{"text": "Взял №1", "callback_data": "ack:1"}]]

    asyncio.run(bot.remind(waiting, escalate=True))
    own, seniors = calls[1][1], calls[2][1]
    assert (own["chat_id"], seniors["chat_id"]) == ("-100", "-200")
    assert seniors["text"].startswith("Дежурные не ответили. Никто не взял, расследований 10:")
    assert (
        own["text"].endswith("и ещё 2, они в интерфейсе dozorny") and len(own["reply_markup"]["inline_keyboard"]) == 8
    )

    alone, sent = telegram()  # чат старших не задан: эскалировать некуда, пишем туда же
    asyncio.run(alone.remind(waiting[:1], escalate=True))
    assert [c[1]["chat_id"] for c in sent] == ["-100"]
    asyncio.run(alone.taken(3, "ShopDown", "Оля"))
    assert sent[-1][1]["text"] == "Расследование №3 (ShopDown) взял Оля, в интерфейсе dozorny."


# --- интерфейс, API и настройки ---


def test_investigation_can_be_taken_from_the_page_and_the_chat_is_told():
    pager = FakePager()
    store, worker = investigated(pager)
    app = create_app(Deps(intakes={"alertmanager": AlertmanagerIntake()}, worker=worker, token="s3cret"))
    with TestClient(app) as client:
        client.post("/login", content="token=s3cret", follow_redirects=False)
        page = client.get("/investigations/1").text
        assert "Никто не взял" in page and 'action="/investigations/1/ack"' in page
        feed = client.get("/").text
        assert "Никто не взял" in feed and "Взял:" not in feed
        assert client.get("/?show=untaken").text.count('href="/investigations/1"') == 1

        r = client.post("/investigations/1/ack", content="who=%D0%98%D0%BB%D1%8C%D1%8F", follow_redirects=False)
        assert r.status_code == 303 and "dozorny_name=" in r.headers["set-cookie"]
        assert pager.told == [(1, "ShopHighErrorRate", "Илья")]
        page = client.get("/investigations/1").text
        assert "Взял Илья" in page and "в интерфейсе" in page and "/investigations/1/ack" not in page
        assert "Взял: Илья" in client.get("/").text
        assert client.get("/?show=untaken").text.count('href="/investigations/1"') == 0

        # второй не перебивает первого, и чат второй раз не тревожим
        client.post("/investigations/1/ack", content="who=%D0%9E%D0%BB%D1%8F", follow_redirects=False)
        assert store.get(1)["ack_by"] == "Илья" and len(pager.told) == 1
        client.post("/investigations/1/ack", content="who=", follow_redirects=False)  # пустое имя не имя

        # то же через API: для своих инструментов
        auth = {"Authorization": "Bearer s3cret"}
        r = client.post("/api/investigations/1/ack", json={"who": "Оля"}, headers=auth)
        assert r.status_code == 200 and r.json()["by"] == "Илья" and r.json()["fresh"] is False
        assert client.post("/api/investigations/77/ack", json={"who": "Оля"}, headers=auth).status_code == 404
        assert client.post("/api/investigations/1/ack", json={"who": "Оля"}).status_code == 401

    # имя из прошлого раза подставляется само
    _, another = investigated(FakePager())
    app = create_app(Deps(intakes={}, worker=another, token="s3cret"))
    with TestClient(app) as client:
        client.post("/login", content="token=s3cret", follow_redirects=False)
        client.cookies.set("dozorny_name", "%D0%98%D0%BB%D1%8C%D1%8F")
        assert 'value="Илья"' in client.get("/investigations/1").text


CONFIG = """
llm: {base_url: "http://localhost:11434/v1", model: m}
sources:
  - type: prometheus
    url: http://localhost:9090
notify:
  reports_dir: reports
  oncall: {remind_after_min: 15, max_reminders: 2}
"""


def test_reminder_settings_come_from_the_config_and_from_the_integrations_page(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DOZORNY_TOKEN", "s3cret")
    for name in ("TELEGRAM_TOKEN", "TELEGRAM_CHAT_ID", "TELEGRAM_ESCALATION_CHAT_ID"):
        monkeypatch.delenv(name, raising=False)
    (tmp_path / "config.yaml").write_text(CONFIG)
    deps = wiring.build(config.load("config.yaml"))
    assert deps.oncall == oncall.Policy(remind_after=timedelta(minutes=15), max_reminders=2)
    assert oncall.pagers_of(deps.worker.notifiers) == []

    # Telegram подключили в интерфейсе, со своим сроком и чатом старших
    saved = {"telegram_token": TOKEN, "telegram_chat_id": "-100"}
    config.save_integrations({**saved, "telegram_escalation_chat_id": "-200", "telegram_remind_min": "5"})
    wiring.apply_integrations(deps)
    (bot,) = oncall.pagers_of(deps.worker.notifiers)
    assert bot._escalation == "-200"
    assert deps.oncall == oncall.Policy(remind_after=timedelta(minutes=5), max_reminders=2)
    config.save_integrations({**saved, "telegram_remind_min": "0"})
    wiring.apply_integrations(deps)
    assert deps.oncall.on is False  # ноль: не напоминать
    config.save_integrations(saved)
    wiring.apply_integrations(deps)
    assert deps.oncall.remind_after == timedelta(minutes=15)  # срок не задан: как в конфиге

    # неверный срок не сохраняется, и проверочное сообщение при этом не уходит
    with TestClient(create_app(deps)) as client:
        client.post("/login", content="token=s3cret", follow_redirects=False)
        body = "kind=telegram&telegram_chat_id=-100&telegram_remind_min=soon"
        r = client.post("/integrations", content=body)
        assert r.status_code == 422 and "целое число от 0 до 1440" in r.text
        assert TOKEN not in client.get("/integrations").text  # токен на страницу не возвращается

    # Telegram из переменных окружения: чат старших берётся оттуда же
    monkeypatch.setenv("TELEGRAM_TOKEN", TOKEN)
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "-100")
    monkeypatch.setenv("TELEGRAM_ESCALATION_CHAT_ID", "-300")
    (from_env,) = oncall.pagers_of(wiring.build(config.load("config.yaml")).worker.notifiers)
    assert from_env._escalation == "-300"


# --- подключение: чат находится сам ---


def test_telegram_tells_where_the_bot_is_so_nobody_looks_for_the_chat_number():
    updates = [
        {"update_id": 1, "message": {"text": "/start", "chat": {"id": 555, "first_name": "Илья", "type": "private"}}},
        {"update_id": 2, "message": {"text": "ещё раз", "chat": {"id": 555, "first_name": "Илья"}}},
        {"update_id": 3, "my_chat_member": {"chat": {"id": -1007, "title": "Дежурные", "type": "supergroup"}}},
        press_update(4, "ack:7", chat_id=-42),
        {"update_id": 5, "poll": {"id": "x"}},
    ]
    bot, calls = telegram({"getUpdates": (200, updates)})
    assert asyncio.run(bot.chats()) == [("555", "Илья"), ("-1007", "Дежурные"), ("-42", "id -42")]
    # ничего не подтверждаем: этот вопрос не должен съесть нажатия, которых ждёт сам dozorny
    assert "offset" not in calls[0][1] and "message" in calls[0][1]["allowed_updates"]

    wrong, _ = telegram({"getUpdates": (401, None)})
    with pytest.raises(RuntimeError) as err:
        asyncio.run(wrong.chats())
    assert "не узнал токен" in str(err.value) and "SECRET" not in str(err.value)
    busy, _ = telegram({"getUpdates": (409, None)})
    with pytest.raises(RuntimeError) as err:
        asyncio.run(busy.chats())
    assert "Впиши номер чата сам" in str(err.value)


def test_integrations_page_needs_only_the_token_and_finds_the_chat_itself(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DOZORNY_TOKEN", "s3cret")
    for name in ("TELEGRAM_TOKEN", "TELEGRAM_CHAT_ID"):
        monkeypatch.delenv(name, raising=False)
    (tmp_path / "config.yaml").write_text(CONFIG)
    deps = wiring.build(config.load("config.yaml"))
    found: list[tuple[str, str]] = []
    asked: list[str] = []
    sent: list[str] = []

    async def chats(token):
        asked.append(token)
        if token == "bad":
            raise RuntimeError("Telegram не узнал токен бота")
        return found

    async def send(self, title, text):
        sent.append(self._chat_id)

    monkeypatch.setattr(wiring, "telegram_chats", chats)
    monkeypatch.setattr(TelegramNotifier, "send", send)
    with TestClient(create_app(deps)) as client:
        client.post("/login", content="token=s3cret", follow_redirects=False)

        r = client.post("/integrations", content="kind=telegram&telegram_token=bad")
        assert r.status_code == 422 and "не узнал токен" in r.text and config.saved_integrations() == {}

        # боту ещё никто не писал: токен запоминаем, чтобы не вставлять его второй раз
        r = client.post("/integrations", content=f"kind=telegram&telegram_token={TOKEN}&telegram_remind_min=1")
        assert r.status_code == 422 and "нажми «Start»" in r.text and TOKEN not in r.text
        assert config.saved_integrations() == {"telegram_token": TOKEN, "telegram_remind_min": "1"}
        assert oncall.pagers_of(deps.worker.notifiers) == [] and sent == []  # без чата никуда не шлём

        # написали в двух местах: выбирать за человека нельзя
        found[:] = [("555", "Илья"), ("-1007", "Дежурные")]
        r = client.post("/integrations", content="kind=telegram&telegram_token=&telegram_remind_min=1")
        assert r.status_code == 422 and "555 (Илья); -1007 (Дежурные)" in r.text and sent == []

        # чат один: он и подставляется, дальше обычная проверка сообщением
        found[:] = [("555", "Илья")]
        r = client.post("/integrations", content="kind=telegram&telegram_token=&telegram_remind_min=1")
        assert r.status_code == 200 and "Подключено" in r.text and sent == ["555"]
        assert asked[-1] == TOKEN  # пустое поле токена значит «тот, что уже сохранён»
        assert config.saved_integrations()["telegram_chat_id"] == "555"
        assert len(oncall.pagers_of(deps.worker.notifiers)) == 1 and deps.oncall.remind_after == timedelta(minutes=1)

        # номер вписан руками: Telegram про чаты не спрашиваем
        before = len(asked)
        client.post("/integrations", content="kind=telegram&telegram_token=&telegram_chat_id=-1007")
        assert len(asked) == before and sent[-1] == "-1007"

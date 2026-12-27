"""Интеграции из интерфейса: куда уходит разбор, как это сохраняется и что секреты не утекают."""

import asyncio
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from dozorny import config, wiring
from dozorny.adapters.notify.chat import ChatWebhookNotifier, WebhookNotifier
from dozorny.adapters.notify.email import EmailNotifier
from dozorny.api.app import create_app

CONFIG = """
llm: {base_url: "http://localhost:11434/v1", model: m}
sources:
  - type: prometheus
    url: http://localhost:9090
notify: {reports_dir: reports}
"""


@pytest.fixture
def stand(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DOZORNY_TOKEN", "s3cret")
    monkeypatch.delenv("TELEGRAM_TOKEN", raising=False)
    (tmp_path / "config.yaml").write_text(CONFIG)
    deps = wiring.build(config.load("config.yaml"))
    client = TestClient(create_app(deps))
    client.post("/login", content="token=s3cret", follow_redirects=False)
    return deps, client, tmp_path


def test_chat_webhook_sends_the_report_and_trims_a_very_long_one():
    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, text="ok")

    chat = ChatWebhookNotifier("slack", "https://hooks.example/T/B/x", transport=httpx.MockTransport(handler))
    asyncio.run(chat.send("Алерт", "короткий разбор"))
    asyncio.run(chat.send("Алерт", "очень длинный разбор " * 600))
    assert bodies[0] == {"text": "короткий разбор"}
    assert len(bodies[1]["text"]) <= 3800 and bodies[1]["text"].endswith("полный лежит в интерфейсе dozorny.")

    refused = ChatWebhookNotifier(
        "slack",
        "https://hooks.example/T/B/secret",
        transport=httpx.MockTransport(lambda r: httpx.Response(404, text="no_team")),
    )
    with pytest.raises(RuntimeError) as err:
        asyncio.run(refused.send("Алерт", "текст"))
    assert "404" in str(err.value) and "secret" not in str(err.value)  # адрес вебхука это секрет

    own: list[dict] = []
    hook = WebhookNotifier(
        "https://x.example/hook",
        transport=httpx.MockTransport(lambda r: (own.append(json.loads(r.content)), httpx.Response(204))[1]),
    )
    asyncio.run(hook.send("Алерт", "текст"))
    assert own == [{"title": "Алерт", "text": "текст", "source": "dozorny"}]


def test_email_goes_through_the_mail_server_with_login_and_encryption():
    calls: list = []

    class Server:
        def __init__(self, host, port, timeout):
            calls.append(("connect", host, port))

        def __enter__(self):
            return self

        def __exit__(self, *_):
            calls.append(("quit",))

        def starttls(self):
            calls.append(("starttls",))

        def login(self, user, password):
            calls.append(("login", user))

        def send_message(self, message):
            calls.append(("send", message["Subject"], message["To"], message.get_content().strip()))

    mail = EmailNotifier(
        "smtp.example", 587, "dozorny@example.com", ["a@example.com", "b@example.com"], "bot", "pw", connect=Server
    )
    asyncio.run(mail.send("ShopDown", "разбор"))
    assert calls == [
        ("connect", "smtp.example", 587),
        ("starttls",),
        ("login", "bot"),
        ("send", "dozorny: ShopDown", "a@example.com, b@example.com", "разбор"),
        ("quit",),
    ]


def test_integration_is_saved_only_after_the_test_message_went_through(stand, monkeypatch):
    deps, client, tmp_path = stand
    sent: list[tuple[str, str]] = []
    answer = {"status": 200}

    async def fake_send(self, title, text):
        if answer["status"] != 200:
            raise RuntimeError(f"slack ответил {answer['status']}: invalid_token")
        sent.append((self.name, text))

    monkeypatch.setattr(ChatWebhookNotifier, "send", fake_send)
    page = client.get("/integrations").text
    assert "Не подключено" in page and "Slack" in page and "Mattermost" in page and "Почта" in page

    assert client.post("/integrations", content="kind=slack&slack_url=not-an-address").status_code == 422
    answer["status"] = 403
    refused = client.post("/integrations", content="kind=slack&slack_url=https://hooks.slack.example/T1/B1/topsecret")
    assert refused.status_code == 422 and "проверочное сообщение не ушло" in refused.text
    assert not (tmp_path / "data" / "integrations.json").exists()  # нерабочая настройка не сохраняется
    assert [n.name for n in deps.worker.notifiers] == ["file"]

    answer["status"] = 200
    ok = client.post("/integrations", content="kind=slack&slack_url=https://hooks.slack.example/T1/B1/topsecret")
    assert ok.status_code == 200 and "проверочное сообщение отправлено" in ok.text
    assert sent and sent[0][0] == "slack" and "проверочное сообщение" in sent[0][1]
    assert [n.name for n in deps.worker.notifiers] == ["file", "slack"]  # подключилось без перезапуска
    saved = tmp_path / "data" / "integrations.json"
    assert json.loads(saved.read_text())["slack_url"].endswith("topsecret") and oct(saved.stat().st_mode)[-3:] == "600"
    # секрет на страницу не возвращается ни в каком виде
    assert "topsecret" not in ok.text and "topsecret" not in client.get("/integrations").text
    assert "сохранено, оставь пустым" in client.get("/integrations").text

    # после перезапуска канал на месте
    deps.worker.store.close()
    again = wiring.build(config.load("config.yaml"))
    assert [n.name for n in again.worker.notifiers] == ["file", "slack"]
    again.worker.store.close()

    gone = client.post("/integrations", content="kind=slack&action=remove")
    assert "Отключено" in gone.text and [n.name for n in deps.worker.notifiers] == ["file"]
    assert "slack_url" not in json.loads(saved.read_text())


def test_incomplete_or_unknown_integration_is_refused_and_page_needs_the_secret(stand):
    _, client, _ = stand
    assert client.post("/integrations", content="kind=telegram&telegram_token=123:abc").status_code == 422  # нет чата
    assert client.post("/integrations", content="kind=email&email_to=a@example.com").status_code == 422  # нет сервера
    assert client.post("/integrations", content="kind=pager&x=1").status_code == 422
    client.post("/logout")
    assert client.get("/integrations", follow_redirects=False).status_code == 303
    assert (
        client.post(
            "/integrations", content="kind=slack&slack_url=https://x.example/h", follow_redirects=False
        ).status_code
        == 303
    )

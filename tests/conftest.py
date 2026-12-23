import json
from datetime import UTC, datetime, timedelta

import pytest

from dozorny.adapters.store.sqlite import SQLiteStore
from dozorny.core.models import Alert, Answer, Check, Evidence, Playbook, Redacted
from dozorny.core.worker import Worker

LOG_LINE = "order 123 failed: OperationalError: connection to db refused password=supersecret"
GOOD_ANSWER = {
    "cause": "Сервис не может подключиться к базе.",
    "evidence": [
        {"claim": "В логе ошибка подключения", "quote": "OperationalError: connection to db refused"},
        {"claim": "Диск переполнен", "quote": "No space left on device /var/lib/postgresql"},
    ],
    "checks": [2, 7, 2],
    "confidence": "high",
    "confidence_reason": "ошибка прямо в логе",
}
PLAYBOOK = Playbook(
    name="shop",
    match={"job": "shop"},
    context="Сервис в docker compose, база Postgres db:5432.",
    checks=(Check("Жив ли контейнер базы", "docker compose ps db"), Check("Лог базы", "docker compose logs db")),
)


class FakeCollector:
    name = "fake"

    async def collect(self, alert, start, end):
        return [Evidence("fake", "Логи", f"x3 12:00:01..12:00:09 [ОШИБКА]\n    {LOG_LINE}", {"lines": 3})]


class BrokenCollector:
    name = "broken"

    async def collect(self, alert, start, end):
        raise ConnectionError("no route")


class FakeReasoner:
    model = "fake-model"

    def __init__(self, answer=None, fail=False):
        self.answer = json.dumps(GOOD_ANSWER, ensure_ascii=False) if answer is None else answer
        self.fail = fail
        self.prompts: list[Redacted] = []
        self.schemas: list[dict | None] = []

    async def ask(self, system, prompt, schema=None):
        assert isinstance(prompt, Redacted), "в модель должен приходить только замаскированный текст"
        self.prompts.append(prompt)
        self.schemas.append(schema)
        if self.fail:
            raise TimeoutError("model is down")
        return Answer(self.answer, 100, 20)


class MemoryNotifier:
    name = "memory"

    def __init__(self):
        self.sent: list[tuple[str, str]] = []

    async def send(self, title, text):
        self.sent.append((title, text))


class BrokenNotifier:
    name = "broken"

    async def send(self, title, text):
        raise RuntimeError("chat is gone")


def make_alert(fingerprint="fp1", status="firing", annotations=None):
    labels = {"alertname": "ShopHighErrorRate", "job": "shop"}
    return Alert("ShopHighErrorRate", status, labels, annotations or {}, datetime.now(UTC), fingerprint)


def make_worker(store, **overrides):
    args = dict(
        store=store,
        collectors=[FakeCollector()],
        reasoner=FakeReasoner(),
        notifiers=[MemoryNotifier()],
        playbooks=[PLAYBOOK],
        before=timedelta(minutes=10),
        after=timedelta(minutes=2),
        cooldown=timedelta(minutes=10),
    )
    args.update(overrides)
    return Worker(**args)


@pytest.fixture
def alert():
    return make_alert()


@pytest.fixture
def store(tmp_path):
    s = SQLiteStore(str(tmp_path / "dozorny.db"))
    yield s
    s.close()

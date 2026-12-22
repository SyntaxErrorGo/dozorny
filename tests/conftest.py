from datetime import UTC, datetime, timedelta

import pytest

from dozorny.core.models import Alert, Answer, Evidence, Redacted


class FakeCollector:
    name = "fake"

    async def collect(self, alert, start, end):
        return [Evidence("fake", "Логи", "x3 db error password=supersecret refused", {"lines": 3})]


class BrokenCollector:
    name = "broken"

    async def collect(self, alert, start, end):
        raise ConnectionError("no route")


class FakeReasoner:
    model = "fake-model"

    def __init__(self, fail=False):
        self.fail = fail
        self.prompts: list[Redacted] = []

    async def ask(self, system, prompt):
        assert isinstance(prompt, Redacted), "в модель должен приходить только замаскированный текст"
        self.prompts.append(prompt)
        if self.fail:
            raise TimeoutError("model is down")
        return Answer("Вероятная причина: база недоступна.", 100, 20)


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


@pytest.fixture
def alert():
    labels = {"alertname": "ShopHighErrorRate", "job": "shop"}
    return Alert("ShopHighErrorRate", "firing", labels, {}, datetime.now(UTC), "fp1")


@pytest.fixture
def window():
    return {"before": timedelta(minutes=10), "after": timedelta(minutes=2)}

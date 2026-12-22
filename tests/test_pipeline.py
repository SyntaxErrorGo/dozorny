import asyncio
import time
from datetime import datetime, timezone

from fastapi.testclient import TestClient

from dozorny.app import create_app
from dozorny.llm import Answer
from dozorny.models import Alert, Evidence
from dozorny.pipeline import investigate


class FakeSource:
    name = "fake"

    async def collect(self, alert, start, end):
        return [Evidence("fake", "Логи", "x3 db error password=supersecret refused", {"lines": 3})]


class BrokenSource:
    name = "broken"

    async def collect(self, alert, start, end):
        raise ConnectionError("no route")


class FakeLLM:
    model = "fake-model"

    def __init__(self, fail=False):
        self.fail = fail
        self.prompts = []

    async def ask(self, prompt):
        self.prompts.append(prompt)
        if self.fail:
            raise TimeoutError("model is down")
        return Answer("Вероятная причина: база недоступна.", 100, 20)


def cfg(tmp_path):
    return {"window": {"before_min": 10, "after_min": 2}, "cooldown_min": 10, "notify": {"reports_dir": str(tmp_path)}}


def alert():
    return Alert("ShopHighErrorRate", "firing", {"alertname": "ShopHighErrorRate", "job": "shop"}, {}, datetime.now(timezone.utc), "fp1")


def test_secret_never_reaches_the_model(tmp_path):
    llm = FakeLLM()
    report = asyncio.run(investigate(alert(), [FakeSource()], llm, cfg(tmp_path)))
    assert "supersecret" not in llm.prompts[0]
    assert "база недоступна" in report
    assert len(list(tmp_path.glob("*.md"))) == 1


def test_one_broken_source_does_not_stop_the_investigation(tmp_path):
    llm = FakeLLM()
    asyncio.run(investigate(alert(), [BrokenSource(), FakeSource()], llm, cfg(tmp_path)))
    assert "недоступен" in llm.prompts[0] and "db error" in llm.prompts[0]


def test_when_model_is_down_report_carries_raw_evidence(tmp_path):
    report = asyncio.run(investigate(alert(), [FakeSource()], FakeLLM(fail=True), cfg(tmp_path)))
    assert "Модель не ответила" in report and "db error" in report and "supersecret" not in report


def test_when_all_sources_fail_model_is_not_called(tmp_path):
    llm = FakeLLM()
    report = asyncio.run(investigate(alert(), [BrokenSource()], llm, cfg(tmp_path)))
    assert llm.prompts == [] and "Ни один источник не ответил" in report


def test_webhook_accepts_firing_once_and_skips_resolved(tmp_path):
    llm = FakeLLM()
    one = {"status": "firing", "labels": {"alertname": "A", "job": "shop"}, "startsAt": "2026-01-01T12:00:00Z", "fingerprint": "f"}
    with TestClient(create_app(cfg(tmp_path), [FakeSource()], llm)) as client:
        assert client.post("/webhook/alertmanager", json={"alerts": [one]}).json() == {"accepted": 1}
        assert client.post("/webhook/alertmanager", json={"alerts": [one]}).json() == {"accepted": 0}
        assert client.post("/webhook/alertmanager", json={"alerts": [{**one, "status": "resolved", "fingerprint": "g"}]}).json() == {"accepted": 0}
        for _ in range(50):
            if llm.prompts:
                break
            time.sleep(0.05)
        assert client.get("/healthz").json()["model"] == "fake-model"
        assert "dozorny_webhook_alerts_total" in client.get("/metrics").text
    assert len(llm.prompts) == 1

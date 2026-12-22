import time
from datetime import timedelta

from conftest import FakeCollector, FakeReasoner, MemoryNotifier
from fastapi.testclient import TestClient

from dozorny.adapters.intake.alertmanager import AlertmanagerIntake
from dozorny.api.app import create_app
from dozorny.wiring import Deps

ONE = {
    "status": "firing",
    "labels": {"alertname": "A", "job": "shop"},
    "startsAt": "2026-01-01T12:00:00Z",
    "fingerprint": "f",
}


def make():
    reasoner, out = FakeReasoner(), MemoryNotifier()
    deps = Deps(
        intakes={"alertmanager": AlertmanagerIntake()},
        collectors=[FakeCollector()],
        reasoner=reasoner,
        notifiers=[out],
        before=timedelta(minutes=10),
        after=timedelta(minutes=2),
        cooldown_min=10,
    )
    return create_app(deps), reasoner, out


def test_webhook_accepts_firing_once_and_skips_resolved():
    app, reasoner, out = make()
    with TestClient(app) as client:
        post = lambda body: client.post("/webhook/alertmanager", json=body).json()  # noqa: E731
        assert post({"alerts": [ONE]}) == {"accepted": 1}
        assert post({"alerts": [ONE]}) == {"accepted": 0}
        assert post({"alerts": [{**ONE, "status": "resolved", "fingerprint": "g"}]}) == {"accepted": 0}
        for _ in range(50):
            if out.sent:
                break
            time.sleep(0.05)
        assert client.get("/healthz").json()["model"] == "fake-model"
        assert "dozorny_webhook_alerts_total" in client.get("/metrics").text
    assert len(reasoner.prompts) == 1 and len(out.sent) == 1


def test_unknown_intake_is_404_and_bad_body_is_400():
    app, _, _ = make()
    with TestClient(app) as client:
        assert client.post("/webhook/nagios", json={}).status_code == 404
        assert client.post("/webhook/alertmanager", json=[1, 2]).status_code == 400


def test_alertmanager_payload_is_normalized():
    (alert,) = AlertmanagerIntake().parse({"alerts": [ONE]})
    assert alert.name == "A" and alert.fingerprint == "f" and alert.starts_at.tzinfo is not None
    assert alert.render('service:"$job" and $unknown') == 'service:"shop" and $unknown'

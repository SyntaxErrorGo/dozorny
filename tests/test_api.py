import time

from conftest import make_worker
from fastapi.testclient import TestClient

from dozorny.adapters.intake.alertmanager import AlertmanagerIntake
from dozorny.adapters.store.sqlite import SQLiteStore
from dozorny.api.app import create_app
from dozorny.wiring import Deps

ONE = {
    "status": "firing",
    "labels": {"alertname": "A", "job": "shop"},
    "startsAt": "2026-01-01T12:00:00Z",
    "fingerprint": "f",
}
AUTH = {"Authorization": "Bearer s3cret"}


def make(token="s3cret"):
    worker = make_worker(SQLiteStore(":memory:"))
    return create_app(Deps(intakes={"alertmanager": AlertmanagerIntake()}, worker=worker, token=token)), worker


def wait_for_report(worker):
    for _ in range(100):
        if worker.notifiers[0].sent:
            return
        time.sleep(0.05)
    raise AssertionError("отчёт так и не пришёл")


def denied(client) -> float:
    """Счётчик отказов общий на весь процесс, поэтому в тесте смотрим на прирост."""
    for line in client.get("/metrics").text.splitlines():
        if line.startswith("dozorny_auth_denied_total "):
            return float(line.split()[1])
    return 0.0


def test_webhook_queues_firing_once_and_the_worker_investigates_it():
    app, worker = make()
    with TestClient(app) as client:
        post = lambda body: client.post("/webhook/alertmanager", json=body, headers=AUTH).json()  # noqa: E731
        assert post({"alerts": [ONE]}) == {"accepted": 1}
        assert post({"alerts": [ONE]}) == {"accepted": 0}
        assert post({"alerts": [{**ONE, "status": "resolved", "fingerprint": "g"}]}) == {"accepted": 0}
        wait_for_report(worker)

        listing = client.get("/api/investigations", headers=AUTH).json()
        assert [(i["id"], i["status"], i["result"]) for i in listing] == [(1, "done", "ok")]
        one = client.get("/api/investigations/1", headers=AUTH).json()
        assert one["alert"]["labels"]["job"] == "shop" and "Вероятная причина" in one["report"]

        r = client.post("/api/investigations/1/feedback", json={"verdict": "correct"}, headers=AUTH)
        assert r.status_code == 201
        assert client.get("/api/investigations", headers=AUTH).json()[0]["verdict"] == "correct"
        assert client.post("/api/investigations/1/feedback", json={"verdict": "ok"}, headers=AUTH).status_code == 422
        assert client.post("/api/investigations/9/feedback", json={"verdict": "wrong"}, headers=AUTH).status_code == 404
        assert client.get("/api/investigations/9", headers=AUTH).status_code == 404
    assert len(worker.reasoner.prompts) == 1


def test_without_the_secret_nothing_is_accepted_or_shown():
    app, worker = make()
    with TestClient(app) as client:
        before = denied(client)
        assert client.post("/webhook/alertmanager", json={"alerts": [ONE]}).status_code == 401
        wrong = {"Authorization": "Bearer nope"}
        assert client.post("/webhook/alertmanager", json={"alerts": [ONE]}, headers=wrong).status_code == 401
        assert client.get("/api/investigations").status_code == 401
        assert client.get("/api/investigations/1").status_code == 401
        ok = client.post("/webhook/alertmanager", json={"alerts": [ONE]}, headers={"X-Dozorny-Token": "s3cret"})
        assert ok.status_code == 202
        # здоровье и метрики открыты: их опрашивают оркестратор и Prometheus
        assert client.get("/healthz").json()["auth"] is True
        assert denied(client) - before == 4
    assert worker.store.recent(10)[0]["id"] == 1


def test_anonymous_mode_accepts_without_a_secret():
    app, _ = make(token="")
    with TestClient(app) as client:
        assert client.post("/webhook/alertmanager", json={"alerts": [ONE]}).status_code == 202
        assert client.get("/healthz").json()["auth"] is False


def test_map_endpoint_needs_the_secret_and_says_when_there_is_no_map():
    app, worker = make()
    with TestClient(app) as client:
        assert client.get("/api/map").status_code == 401
        assert client.get("/api/map", headers=AUTH).status_code == 404
        saved = {"discovered_at": worker._clock().isoformat(), "namespaces": ["shop"], "components": []}
        worker.store.save_map(saved, worker._clock())
        assert client.get("/api/map", headers=AUTH).json()["namespaces"] == ["shop"]


def test_unknown_intake_is_404_and_bad_body_is_400():
    app, _ = make()
    with TestClient(app) as client:
        assert client.post("/webhook/nagios", json={}, headers=AUTH).status_code == 404
        assert client.post("/webhook/alertmanager", json=[1, 2], headers=AUTH).status_code == 400


def test_alertmanager_payload_is_normalized():
    (alert,) = AlertmanagerIntake().parse({"alerts": [ONE]})
    assert alert.name == "A" and alert.fingerprint == "f" and alert.starts_at.tzinfo is not None
    assert alert.render('service:"$job" and $unknown') == 'service:"shop" and $unknown'
    assert alert.missing_labels('service:"$job" pod:"$pod" ns:"${namespace}"') == ["pod", "namespace"]
    assert alert.missing_labels('up{job=~"api$"}') == []

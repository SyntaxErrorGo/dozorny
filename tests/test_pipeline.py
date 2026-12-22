import asyncio
from datetime import UTC, datetime, timedelta

from conftest import BrokenCollector, BrokenNotifier, FakeCollector, FakeReasoner, MemoryNotifier

from dozorny.core.models import Alert
from dozorny.core.pipeline import investigate, window_for
from dozorny.core.policy import Cooldown


def run(alert, window, collectors, reasoner, notifiers):
    return asyncio.run(investigate(alert, collectors=collectors, reasoner=reasoner, notifiers=notifiers, **window))


def test_secret_never_reaches_the_model(alert, window):
    reasoner, out = FakeReasoner(), MemoryNotifier()
    report = run(alert, window, [FakeCollector()], reasoner, [out])
    assert "supersecret" not in reasoner.prompts[0].text
    assert "база недоступна" in report
    assert out.sent == [("ShopHighErrorRate", report)]


def test_one_broken_source_does_not_stop_the_investigation(alert, window):
    reasoner = FakeReasoner()
    run(alert, window, [BrokenCollector(), FakeCollector()], reasoner, [MemoryNotifier()])
    assert "недоступен" in reasoner.prompts[0].text and "db error" in reasoner.prompts[0].text


def test_when_model_is_down_report_carries_raw_evidence(alert, window):
    report = run(alert, window, [FakeCollector()], FakeReasoner(fail=True), [MemoryNotifier()])
    assert "Модель не ответила" in report and "db error" in report and "supersecret" not in report


def test_when_all_sources_fail_model_is_not_called(alert, window):
    reasoner = FakeReasoner()
    report = run(alert, window, [BrokenCollector()], reasoner, [MemoryNotifier()])
    assert reasoner.prompts == [] and "Ни один источник не ответил" in report


def test_one_broken_channel_does_not_block_the_others(alert, window):
    out = MemoryNotifier()
    run(alert, window, [FakeCollector()], FakeReasoner(), [BrokenNotifier(), out])
    assert len(out.sent) == 1


def test_window_never_ends_in_the_future(alert):
    now = datetime(2026, 1, 1, 12, 0, 30, tzinfo=UTC)
    fired = Alert("A", "firing", {}, {}, datetime(2026, 1, 1, 12, 0, tzinfo=UTC), "f")
    start, end = window_for(fired, timedelta(minutes=10), timedelta(minutes=2), now=now)
    assert start == datetime(2026, 1, 1, 11, 50, tzinfo=UTC) and end == now


def test_cooldown_skips_repeats_until_time_passes(alert):
    clock = [0.0]
    cooldown = Cooldown(minutes=10, clock=lambda: clock[0])
    assert cooldown.decide(alert) == "accepted"
    clock[0] = 599
    assert cooldown.decide(alert) == "cooldown"
    clock[0] = 601
    assert cooldown.decide(alert) == "accepted"
    resolved = Alert(alert.name, "resolved", alert.labels, {}, alert.starts_at, "other")
    assert cooldown.decide(resolved) == "resolved"

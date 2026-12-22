from datetime import datetime, timedelta, timezone

from dozorny import logs
from dozorny.redact import redact
from dozorny.sources.prometheus import summarize

T0 = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)


def test_redact_masks_secrets_and_keeps_the_rest():
    text = (
        "connect postgres://shop:hunter2@db:5432/shop failed; password=qwerty123 "
        "Authorization: Bearer abcdef1234567890 user ivan@example.ru phone +7 (999) 123-45-67 status=503"
    )
    out, n = redact(text)
    for secret in ("hunter2", "qwerty123", "abcdef1234567890", "ivan@example.ru", "123-45-67"):
        assert secret not in out
    assert "status=503" in out and "db:5432" in out
    assert n >= 5


def test_cluster_folds_lines_that_differ_only_in_numbers():
    rows = [(T0 + timedelta(seconds=i), "info", f"order {i} created in {i * 3} ms") for i in range(50)]
    rows += [(T0 + timedelta(minutes=9, seconds=i), "error", f"db error: connection to 10.0.0.{i} refused") for i in range(5)]
    clusters = logs.cluster(rows)
    assert sorted(c.count for c in clusters) == [5, 50]
    top = logs.rank(clusters, T0, T0 + timedelta(minutes=10))
    assert top[0].bad and top[0].count == 5
    text = logs.render(top, T0, T0 + timedelta(minutes=10))
    assert "ОШИБКА" in text and "НОВОЕ" in text


def test_summarize_finds_the_moment_growth_started():
    base = T0.timestamp()
    points = [(base + i * 15, 0.01) for i in range(20)] + [(base + (20 + i) * 15, 0.6) for i in range(5)]
    line = summarize(points)
    assert "максимум 0.6" in line
    assert "рост начался в 12:05:00" in line


def test_summarize_handles_empty_and_nan():
    assert summarize([]) == "нет данных"
    assert summarize([(1.0, float("nan"))]) == "нет данных"

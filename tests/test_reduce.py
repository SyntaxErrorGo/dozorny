from datetime import UTC, datetime, timedelta

from dozorny.reduce import logs
from dozorny.reduce.series import summarize

T0 = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


def test_cluster_folds_lines_that_differ_only_in_numbers():
    rows = [(T0 + timedelta(seconds=i), "info", f"order {i} created in {i * 3} ms") for i in range(50)]
    rows += [
        (T0 + timedelta(minutes=9, seconds=i), "error", f"db error: connection to 10.0.0.{i} refused") for i in range(5)
    ]
    clusters = logs.cluster(rows)
    assert sorted(c.count for c in clusters) == [5, 50]
    top = logs.rank(clusters, T0, T0 + timedelta(minutes=10))
    assert top[0].bad and top[0].count == 5
    text = logs.render(top, T0, T0 + timedelta(minutes=10))
    assert "ОШИБКА" in text and "НОВОЕ" in text


def series(*values, step=15):
    return [(T0.timestamp() + i * step, v) for i, v in enumerate(values)]


def test_summarize_names_the_moment_of_the_sharpest_change():
    line = summarize(series(*[0.01] * 20, *[0.6] * 5))
    assert "максимум 0.6" in line
    assert "самое резкое изменение: с 0.01 до 0.6 в 12:05:00" in line


def test_summarize_flat_series_is_one_short_phrase():
    assert summarize(series(*[1.0] * 10)) == "всё время ровно 1"


def test_summarize_says_when_a_series_stopped_before_the_window_ended():
    points = series(4.0, 4.5, 4.2, 4.4)  # последнее значение в 12:00:45
    end = T0.timestamp() + 300
    assert summarize(points, window_end=end).endswith("последнее 4.4; после 12:00:45 значений нет")
    assert summarize(series(*[1.0] * 4), window_end=end) == "всё время ровно 1; после 12:00:45 значений нет"
    # ряд дошёл до конца окна, значит ничего не оборвалось
    assert "значений нет" not in summarize(points, window_end=T0.timestamp() + 50)
    # редкая метрика: раз в пять минут. Минута тишины для неё обычное дело
    assert "значений нет" not in summarize(series(1.0, 2.0, 3.0, step=300), window_end=T0.timestamp() + 700)


def test_summarize_ignores_noise():
    assert "резкое" not in summarize(series(0.046, 0.047, 0.046, 0.048, 0.047))


def test_summarize_does_not_invent_a_baseline_for_a_short_series():
    # ряд начался уже во время сбоя: раньше функция выдавала сбой за «типичное значение»
    line = summarize(series(0.2, 0.5, 0.8), window_start=T0.timestamp() - 480)
    assert "данные есть только с 12:00:00" in line
    assert "типичное" not in line


def test_summarize_handles_empty_and_nan():
    assert summarize([]) == "нет данных"
    assert summarize([(1.0, float("nan"))]) == "нет данных"


def test_silence_is_reported_when_a_busy_log_stops():
    times = [T0 + timedelta(seconds=i / 5) for i in range(600)]  # пять строк в секунду две минуты
    note = logs.silence(times, T0 + timedelta(minutes=3))
    assert note == "Последняя строка лога в 12:01:59, после этого логов нет 60 с до конца окна."


def test_no_silence_note_for_a_flowing_or_naturally_sparse_log():
    busy = [T0 + timedelta(seconds=i / 5) for i in range(600)]
    assert logs.silence(busy, T0 + timedelta(minutes=2, seconds=5)) is None
    sparse = [T0 + timedelta(minutes=i) for i in range(30)]  # строка в минуту
    assert logs.silence(sparse, T0 + timedelta(minutes=32)) is None
    assert logs.silence(busy[:5], T0 + timedelta(hours=1)) is None  # слишком мало строк, чтобы судить

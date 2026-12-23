"""Сжатие временного ряда: сотня точек превращается в одну строку, понятную модели."""

from __future__ import annotations

import math
from datetime import UTC, datetime

LATE_START_S = 60  # если ряд начался позже начала окна на столько секунд, говорим об этом явно


def _hhmmss(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).strftime("%H:%M:%S")


def _stopped(points: list[tuple[float, float]], window_end: float | None) -> str | None:
    """Замечает, что ряд оборвался до конца окна: источник перестал отдавать значения.

    Порог зависит от ритма самого ряда: для метрики, которая снимается раз в пять минут, минута тишины это норма.
    """
    if window_end is None or len(points) < 3:
        return None
    last = points[-1][0]
    usual = (last - points[0][0]) / (len(points) - 1)
    if window_end - last > max(LATE_START_S, 5 * usual):
        return f"после {_hhmmss(last)} значений нет"
    return None


def summarize(
    points: list[tuple[float, float]], window_start: float | None = None, window_end: float | None = None
) -> str:
    """points: пары (unix-время, значение). window_start и window_end: границы окна, если известны.

    Функция ничего не знает о том, когда случился сбой, и не пытается угадать «норму»:
    при коротком ряде такая догадка врёт. Она описывает форму ряда, вывод делает модель.
    """
    points = [(t, v) for t, v in points if not math.isnan(v) and not math.isinf(v)]
    if not points:
        return "нет данных"
    values = [v for _, v in points]
    parts = []
    if window_start is not None and points[0][0] - window_start > LATE_START_S:
        parts.append(f"данные есть только с {_hhmmss(points[0][0])}")

    lo, hi = min(values), max(values)
    spread = hi - lo
    stopped = _stopped(points, window_end)
    if spread <= 1e-9 * max(1.0, abs(hi)):
        parts.append(f"всё время ровно {hi:.4g}")
        if stopped:
            parts.append(stopped)
        return "; ".join(parts)

    t_max = max(points, key=lambda p: p[1])[0]
    # у оборвавшегося ряда нет «сейчас»: последнее значение устарело
    last_word = "последнее" if stopped else "сейчас"
    parts.append(
        f"в начале {values[0]:.4g}, минимум {lo:.4g}, максимум {hi:.4g} в {_hhmmss(t_max)}, "
        f"{last_word} {values[-1]:.4g}"
    )

    # самый резкий перепад между соседними точками, если он заметен на фоне всего ряда
    if len(points) > 2 and spread > 0.2 * max(abs(hi), abs(lo)):
        i = max(range(1, len(points)), key=lambda k: abs(values[k] - values[k - 1]))
        if abs(values[i] - values[i - 1]) >= 0.4 * spread:
            parts.append(f"самое резкое изменение: с {values[i - 1]:.4g} до {values[i]:.4g} в {_hhmmss(points[i][0])}")
    if stopped:
        parts.append(stopped)
    return "; ".join(parts)

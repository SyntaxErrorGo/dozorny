"""Сжатие временного ряда: сотня точек превращается в одну строку, понятную модели."""

from __future__ import annotations

import math
from datetime import UTC, datetime
from statistics import median


def _hhmmss(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).strftime("%H:%M:%S")


def summarize(points: list[tuple[float, float]]) -> str:
    """points: пары (unix-время, значение)."""
    points = [(t, v) for t, v in points if not math.isnan(v) and not math.isinf(v)]
    if not points:
        return "нет данных"
    values = [v for _, v in points]
    t_max, v_max = max(points, key=lambda p: p[1])
    base = median(values[: max(1, len(values) // 3)])
    line = (
        f"в начале окна {values[0]:.4g}, типичное до сбоя {base:.4g}, "
        f"максимум {v_max:.4g} в {_hhmmss(t_max)}, сейчас {values[-1]:.4g}"
    )
    threshold = max(base * 2, base + 1e-9)
    if v_max > threshold:
        for t, v in points:
            if v > threshold:
                line += f"; рост начался в {_hhmmss(t)}"
                break
    return line

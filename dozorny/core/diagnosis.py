"""Разбор ответа модели и проверка цитат.

Модель может ошибаться, поэтому её ответу не верим на слово:
цитаты сверяем с тем, что реально собрано, а номера проверок с плейбуком.
"""

from __future__ import annotations

import json
import re
from typing import Any

from .models import Claim, Diagnosis

# Порядок полей важен: модель пишет ответ слева направо, и доказательства должны появиться раньше вывода.
SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["evidence", "cause", "checks", "confidence", "confidence_reason"],
    "properties": {
        "evidence": {
            "type": "array",
            "maxItems": 4,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["quote", "claim"],
                "properties": {"quote": {"type": "string"}, "claim": {"type": "string"}},
            },
        },
        "cause": {"type": "string"},
        "checks": {"type": "array", "items": {"type": "integer"}},
        "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
        "confidence_reason": {"type": "string"},
    },
}

MIN_QUOTE = 8  # короче этого цитата найдётся где угодно и ничего не доказывает
_WS = re.compile(r"\s+")
_TOKEN = re.compile(r"[\w.:/-]{3,}")
# Число целиком, вместе с дробной частью и временем: 0.1518, 11:19:05, 1,2
_NUMBER = re.compile(r"\d+(?:[.:,]\d+)*")
_EDGES = " \t\n\"'«»`….,;"


def _norm(text: str) -> str:
    return _WS.sub(" ", text.lower().replace("ё", "е")).strip(_EDGES)


def verify(quote: str, data: str) -> tuple[bool, str]:
    """Есть ли цитата в собранных данных. Возвращает (да или нет, пояснение)."""
    q = _norm(quote)
    if len(q) < MIN_QUOTE:
        return False, "цитата слишком короткая, чтобы её проверить"
    if q in _norm(data):
        return True, ""
    # модель часто обрезает строку или меняет пару слов: ищем строку данных, где есть почти все слова цитаты
    tokens = set(_TOKEN.findall(q))
    numbers = set(_NUMBER.findall(q))
    wrong_numbers = False
    if len(tokens) >= 3:
        for line in data.splitlines():
            line_norm = _norm(line)
            if sum(t in line_norm for t in tokens) / len(tokens) < 0.8:
                continue
            # Слова модель может переставить или обрезать, а цифры это и есть факт. Цитата, в которой
            # слова от одной строки, а числа от другой, ничего не подтверждает.
            if numbers <= set(_NUMBER.findall(line_norm)):
                return True, "близко к тексту"
            wrong_numbers = True
    if wrong_numbers:
        return False, "слова как в данных, а цифры другие"
    return False, "цитаты нет в собранных данных"


def _extract_json(text: str) -> dict[str, Any] | None:
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(text[start : end + 1])
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def parse(text: str, data: str, n_checks: int) -> Diagnosis | None:
    """Превращает ответ модели в Diagnosis. None, если ответ не в формате."""
    raw = _extract_json(text)
    if raw is None or not isinstance(raw.get("cause"), str) or not raw["cause"].strip():
        return None

    claims = []
    items = raw.get("evidence")
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        claim, quote = str(item.get("claim", "")).strip(), str(item.get("quote", "")).strip()
        if not claim and not quote:
            continue
        ok, note = verify(quote, data)
        claims.append(Claim(claim or quote, quote, ok, note))

    checks: list[int] = []
    numbers = raw.get("checks")
    for n in numbers if isinstance(numbers, list) else []:
        if isinstance(n, int) and not isinstance(n, bool) and 1 <= n <= n_checks and n not in checks:
            checks.append(n)

    confidence = raw.get("confidence") if raw.get("confidence") in ("low", "medium", "high") else "low"
    reason = str(raw.get("confidence_reason", "")).strip()
    if not any(c.verified for c in claims):
        # вывод без единой подтверждённой цитаты не может быть уверенным, что бы ни написала модель
        confidence, reason = "low", "ни одна цитата не подтвердилась собранными данными"
    return Diagnosis(raw["cause"].strip(), tuple(claims), tuple(checks), str(confidence), reason)

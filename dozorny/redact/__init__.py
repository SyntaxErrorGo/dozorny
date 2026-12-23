"""Маскирование секретов и персональных данных перед отправкой в модель."""

from __future__ import annotations

import re

from ..core.models import Redacted

RULES: list[tuple[str, re.Pattern[str], str]] = [
    ("jwt", re.compile(r"\beyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]{8,}\b"), "<JWT>"),
    ("bearer", re.compile(r"(?i)\b(bearer|basic)\s+[\w.~+/=-]{8,}"), r"\1 <TOKEN>"),
    (
        "kv_secret",
        re.compile(
            r"(?i)\b(pass(?:word|wd)?|secret|token|api[_-]?key|access[_-]?key|authorization)"
            r"(\"?\s*[=:]\s*\"?)(?!<SECRET>)([^\s\"',;&]+)"
        ),
        r"\1\2<SECRET>",
    ),
    ("url_creds", re.compile(r"(\w+://[^/\s:@]+):([^@\s/]+)@"), r"\1:<SECRET>@"),
    ("email", re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b"), "<EMAIL>"),
    # Шестнадцать цифр после точки это хвост дробного числа, а не карта: 3.500418027971862
    ("card", re.compile(r"(?<![.\d])\b(?:\d{4}[ -]?){3}\d{4}\b"), "<CARD>"),
    ("phone", re.compile(r"(?<!\d)(?:\+7|8)[ (-]*\d{3}[ )-]*\d{3}[ -]*\d{2}[ -]*\d{2}(?!\d)"), "<PHONE>"),
    ("long_key", re.compile(r"\b[A-Za-z0-9+/_-]{40,}={0,2}"), "<KEY>"),
]


def redact(text: str) -> Redacted:
    total = 0
    for _name, pattern, repl in RULES:
        text, n = pattern.subn(repl, text)
        total += n
    return Redacted(text=text, masked=total)


def join(*parts: Redacted, sep: str = "\n\n") -> Redacted:
    """Склеивает уже замаскированные куски, не маскируя их повторно."""
    return Redacted(text=sep.join(p.text for p in parts), masked=sum(p.masked for p in parts))

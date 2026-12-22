"""Маскирование секретов и персональных данных перед отправкой в модель."""
from __future__ import annotations

import re

RULES: list[tuple[str, re.Pattern, str]] = [
    ("jwt", re.compile(r"\beyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]{8,}\b"), "<JWT>"),
    ("bearer", re.compile(r"(?i)\b(bearer|basic)\s+[\w.~+/=-]{8,}"), r"\1 <TOKEN>"),
    (
        "kv_secret",
        re.compile(r"(?i)\b(pass(?:word|wd)?|secret|token|api[_-]?key|access[_-]?key|authorization)(\"?\s*[=:]\s*\"?)([^\s\"',;&]+)"),
        r"\1\2<SECRET>",
    ),
    ("url_creds", re.compile(r"(\w+://[^/\s:@]+):([^@\s/]+)@"), r"\1:<SECRET>@"),
    ("email", re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b"), "<EMAIL>"),
    ("card", re.compile(r"\b(?:\d{4}[ -]?){3}\d{4}\b"), "<CARD>"),
    ("phone", re.compile(r"(?<!\d)(?:\+7|8)[ (-]*\d{3}[ )-]*\d{3}[ -]*\d{2}[ -]*\d{2}(?!\d)"), "<PHONE>"),
    ("long_key", re.compile(r"\b[A-Za-z0-9+/_-]{40,}={0,2}"), "<KEY>"),
]


def redact(text: str) -> tuple[str, int]:
    """Возвращает текст с масками и число замен."""
    total = 0
    for _name, pattern, repl in RULES:
        text, n = pattern.subn(repl, text)
        total += n
    return text, total

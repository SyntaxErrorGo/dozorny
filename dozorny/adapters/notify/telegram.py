"""Отправляет отчёт в чат Telegram."""

from __future__ import annotations

import httpx

LIMIT = 4000  # у Telegram предел 4096 символов на сообщение


class TelegramNotifier:
    name = "telegram"

    def __init__(self, token: str, chat_id: str, timeout_s: float = 15):
        self._token = token
        self._chat_id = chat_id
        self._timeout_s = timeout_s

    async def send(self, title: str, text: str) -> None:
        async with httpx.AsyncClient(timeout=self._timeout_s) as client:
            for i in range(0, len(text), LIMIT):
                r = await client.post(
                    f"https://api.telegram.org/bot{self._token}/sendMessage",
                    json={"chat_id": self._chat_id, "text": text[i : i + LIMIT], "disable_web_page_preview": True},
                )
                if r.status_code != 200:
                    # текст ошибки без URL: в URL лежит токен бота
                    raise RuntimeError(f"Telegram ответил {r.status_code}: {r.text[:200]}")

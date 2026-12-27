"""Отправляет отчёт в чат через входящий вебхук: так устроены Slack, Mattermost и совместимые с ними."""

from __future__ import annotations

import httpx

LIMIT = 3800  # у чатов свой предел на сообщение, а длинный разбор в ленте канала никто не читает
TAIL = "\n\n…отчёт обрезан, полный лежит в интерфейсе dozorny."


class ChatWebhookNotifier:
    def __init__(self, name: str, url: str, timeout_s: float = 15, transport: httpx.AsyncBaseTransport | None = None):
        self.name = name
        self._url = url
        self._timeout_s = timeout_s
        self._transport = transport  # подменяется в тестах

    async def send(self, title: str, text: str) -> None:
        body = text if len(text) <= LIMIT else text[: LIMIT - len(TAIL)] + TAIL
        async with httpx.AsyncClient(timeout=self._timeout_s, transport=self._transport) as client:
            r = await client.post(self._url, json={"text": body})
        if r.status_code >= 300:
            # адрес вебхука сам является секретом: в текст ошибки он не попадает
            raise RuntimeError(f"{self.name} ответил {r.status_code}: {r.text[:200]}")


class WebhookNotifier:
    """Произвольный вебхук: отчёт уходит как JSON с заголовком и текстом. Для своих систем и автоматизаций."""

    name = "webhook"

    def __init__(self, url: str, timeout_s: float = 15, transport: httpx.AsyncBaseTransport | None = None):
        self._url = url
        self._timeout_s = timeout_s
        self._transport = transport

    async def send(self, title: str, text: str) -> None:
        async with httpx.AsyncClient(timeout=self._timeout_s, transport=self._transport) as client:
            r = await client.post(self._url, json={"title": title, "text": text, "source": "dozorny"})
        if r.status_code >= 300:
            raise RuntimeError(f"вебхук ответил {r.status_code}: {r.text[:200]}")

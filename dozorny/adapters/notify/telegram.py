"""Отправляет отчёт в чат Telegram и принимает ответ дежурного: кнопку «Взял» под отчётом.

Нажатия бот забирает сам, длинным опросом. Входящий адрес снаружи для этого не нужен, dozorny может стоять
в закрытом контуре. Цена одна: обновления бота должен забирать только dozorny. Если у бота включён вебхук или
тем же токеном пользуется другая программа, Telegram отвечает 409, и кнопка не работает. Бот нужен отдельный.
"""

from __future__ import annotations

import contextlib
import logging
from collections.abc import Sequence
from typing import Any

import httpx

from ...core.models import Press, Waiting

log = logging.getLogger("dozorny.notify.telegram")

LIMIT = 4000  # у Telegram предел 4096 символов на сообщение
POLL_S = 25  # сколько Telegram держит запрос открытым, пока нажатий нет
BUTTON = "Взял"
BUTTON_LIMIT = 60  # подпись длиннее Telegram обрежет сам, и некрасиво
REMIND_ROWS = 8  # больше кнопок под одним сообщением читать уже нельзя
PREFIX = "ack:"


def _keyboard(rows: Sequence[tuple[str, int]]) -> dict[str, Any]:
    return {"inline_keyboard": [[{"text": text, "callback_data": f"{PREFIX}{number}"}] for text, number in rows]}


def _who(user: dict[str, Any]) -> str:
    name = " ".join(str(user.get(k) or "").strip() for k in ("first_name", "last_name")).strip()
    return name or (f"@{user['username']}" if user.get("username") else f"id {user.get('id', '?')}")


class TelegramNotifier:
    name = "telegram"

    def __init__(
        self,
        token: str,
        chat_id: str,
        timeout_s: float = 15,
        escalation_chat_id: str = "",
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self._token = token
        self._chat_id = chat_id
        self._escalation = escalation_chat_id if escalation_chat_id != chat_id else ""
        self._timeout_s = timeout_s
        self._transport = transport
        self._offset = 0  # номер следующего обновления: всё, что раньше, Telegram считает полученным

    def _client(self, timeout_s: float | None = None) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=timeout_s or self._timeout_s, transport=self._transport)

    async def _call(self, client: httpx.AsyncClient, method: str, payload: dict[str, Any]) -> Any:
        r = await client.post(f"https://api.telegram.org/bot{self._token}/{method}", json=payload)
        if r.status_code != 200:
            # текст ошибки без URL: в URL лежит токен бота
            raise RuntimeError(f"Telegram ответил {r.status_code}: {r.text[:200]}")
        return r.json().get("result")

    async def _say(self, chat_id: str, text: str, keyboard: dict[str, Any] | None = None, **extra: Any) -> None:
        async with self._client() as client:
            chunks = [text[i : i + LIMIT] for i in range(0, len(text), LIMIT)] or [""]
            for n, chunk in enumerate(chunks):
                # ссылки в отчёте не должны разворачиваться в картинку на пол-экрана
                payload = {"chat_id": chat_id, "text": chunk, "link_preview_options": {"is_disabled": True}, **extra}
                if keyboard and n == len(chunks) - 1:
                    payload["reply_markup"] = keyboard  # кнопка под последним куском: он и остаётся на экране
                await self._call(client, "sendMessage", payload)

    async def chats(self) -> list[tuple[str, str]]:
        """Где бот есть: номер и название каждого чата, в котором ему недавно писали или куда его добавили.

        Нужно при подключении: человек знает токен, а номер чата искать руками неудобно. Telegram помнит такие
        события сутки, поэтому боту достаточно написать что-нибудь прямо перед подключением.
        """
        kinds = ["message", "edited_message", "channel_post", "my_chat_member", "callback_query"]
        async with self._client() as client:
            try:
                updates = await self._call(client, "getUpdates", {"timeout": 0, "allowed_updates": kinds})
            except RuntimeError as exc:
                if "ответил 401" in str(exc) or "ответил 404" in str(exc):
                    raise RuntimeError("Telegram не узнал токен бота: проверь, что он скопирован целиком") from None
                if "ответил 409" in str(exc):
                    raise RuntimeError(
                        "обновления этого бота сейчас забирает кто-то ещё, чаты не видны. Впиши номер чата сам "
                        "или заведи для dozorny отдельного бота"
                    ) from None
                raise
        found: dict[str, str] = {}
        for update in updates or []:
            for kind in kinds:
                event = update.get(kind) or {}
                chat = (event.get("message") or {}).get("chat") if kind == "callback_query" else event.get("chat")
                if chat and chat.get("id") is not None:
                    found[str(chat["id"])] = str(chat.get("title") or "") or _who(chat)
        return list(found.items())

    async def send(self, title: str, text: str) -> None:
        await self._say(self._chat_id, text)

    async def page(self, investigation_id: int, title: str, text: str) -> None:
        await self._say(self._chat_id, text, _keyboard([(BUTTON, investigation_id)]))

    def _ours(self, chat: dict[str, Any]) -> bool:
        """Нажатие пришло из чата, куда dozorny пишет сам. Бота могли добавить куда угодно ещё."""
        known = {self._chat_id, self._escalation} - {""}
        return str(chat.get("id")) in known or (bool(chat.get("username")) and f"@{chat['username']}" in known)

    async def presses(self) -> list[Press]:
        async with self._client(POLL_S + 10) as client:
            try:
                updates = await self._call(
                    client,
                    "getUpdates",
                    {"offset": self._offset, "timeout": POLL_S, "allowed_updates": ["callback_query"]},
                )
            except RuntimeError as exc:
                if "ответил 409" in str(exc):
                    raise RuntimeError(
                        "обновления этого бота забирает кто-то ещё: у него включён вебхук или тем же токеном "
                        "пользуется другая программа. Кнопка «Взял» не заработает, заведи для dozorny отдельного бота"
                    ) from None
                raise
        found: list[Press] = []
        for update in updates or []:
            self._offset = max(self._offset, int(update.get("update_id", 0)) + 1)
            query = update.get("callback_query") or {}
            data = str(query.get("data") or "")
            message = query.get("message") or {}
            if not data.startswith(PREFIX) or not data[len(PREFIX) :].isdigit():
                continue
            ref = {
                "query": query.get("id"),
                "chat": (message.get("chat") or {}).get("id"),
                "message": message.get("message_id"),
                "keyboard": (message.get("reply_markup") or {}).get("inline_keyboard") or [],
                "data": data,
            }
            if not self._ours(message.get("chat") or {}):
                log.warning("нажатие «Взял» из чужого чата пропущено")
                continue
            found.append(Press(int(data[len(PREFIX) :]), _who(query.get("from") or {}), ref))
        return found

    async def answer(self, press: Press, popup: str, by: str = "", announce: str = "") -> None:
        ref = press.ref or {}
        async with self._client() as client:
            # нажатие могло устареть, пока мы были выключены: всплывающий ответ тогда уже некому показать
            with contextlib.suppress(RuntimeError):
                await self._call(client, "answerCallbackQuery", {"callback_query_id": ref.get("query"), "text": popup})
            label = f"{BUTTON}: {by}"[:BUTTON_LIMIT]
            rows = [
                [{**b, "text": label} if by and b.get("callback_data") == ref.get("data") else b for b in row]
                for row in ref.get("keyboard") or []
            ]
            if by and rows != ref.get("keyboard"):
                # Имя встаёт на место кнопки: всем в чате видно, кто занимается, и текст отчёта трогать не надо
                await self._call(
                    client,
                    "editMessageReplyMarkup",
                    {
                        "chat_id": ref.get("chat"),
                        "message_id": ref.get("message"),
                        "reply_markup": {"inline_keyboard": rows},
                    },
                )
        if announce:
            # отдельным ответом на отчёт: смена подписи на кнопке никого в чате не оповещает
            await self._say(
                str(ref.get("chat")),
                announce,
                reply_parameters={"message_id": ref.get("message"), "allow_sending_without_reply": True},
            )

    async def taken(self, investigation_id: int, title: str, who: str) -> None:
        await self._say(self._chat_id, f"Расследование №{investigation_id} ({title}) взял {who}, в интерфейсе dozorny.")

    async def remind(self, waiting: Sequence[Waiting], escalate: bool) -> None:
        shown = list(waiting)[:REMIND_ROWS]
        lines = [f"№{w.investigation_id} {w.title}, ждёт {w.minutes} мин" for w in shown]
        if len(waiting) > len(shown):
            lines.append(f"и ещё {len(waiting) - len(shown)}, они в интерфейсе dozorny")
        head = "Никто не взял:" if len(waiting) == 1 else f"Никто не взял, расследований {len(waiting)}:"
        keyboard = _keyboard([(f"{BUTTON} №{w.investigation_id}", w.investigation_id) for w in shown])
        await self._say(self._chat_id, "\n".join([head, *lines]), keyboard)
        if escalate and self._escalation:
            await self._say(self._escalation, "\n".join(["Дежурные не ответили. " + head, *lines]), keyboard)

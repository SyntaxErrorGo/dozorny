"""Отправляет отчёт письмом через почтовый сервер по SMTP."""

from __future__ import annotations

import asyncio
import smtplib
from collections.abc import Callable
from email.message import EmailMessage
from typing import Any


class EmailNotifier:
    name = "email"

    def __init__(
        self,
        host: str,
        port: int,
        sender: str,
        to: list[str],
        user: str = "",
        password: str = "",
        tls: str = "starttls",  # starttls, ssl или none
        timeout_s: float = 20,
        connect: Callable[..., Any] | None = None,
    ):
        self._host, self._port, self._sender, self._to = host, port, sender, to
        self._user, self._password, self._tls, self._timeout_s = user, password, tls, timeout_s
        self._connect = connect  # подменяется в тестах

    def _deliver(self, title: str, text: str) -> None:
        message = EmailMessage()
        message["Subject"] = f"dozorny: {title}"
        message["From"] = self._sender
        message["To"] = ", ".join(self._to)
        message.set_content(text)
        factory = self._connect or (smtplib.SMTP_SSL if self._tls == "ssl" else smtplib.SMTP)
        with factory(self._host, self._port, timeout=self._timeout_s) as server:
            if self._tls == "starttls":
                server.starttls()
            if self._user:
                server.login(self._user, self._password)
            server.send_message(message)

    async def send(self, title: str, text: str) -> None:
        # почтовая библиотека блокирующая: уводим её в отдельный поток, чтобы разбор очереди не ждал
        await asyncio.to_thread(self._deliver, title, text)

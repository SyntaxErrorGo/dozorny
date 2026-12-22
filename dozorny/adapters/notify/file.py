"""Сохраняет отчёт в файл. Работает всегда, даже без мессенджера."""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime
from pathlib import Path

log = logging.getLogger("dozorny.notify.file")


class FileNotifier:
    name = "file"

    def __init__(self, directory: str):
        self.directory = Path(directory)

    async def send(self, title: str, text: str) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
        safe = re.sub(r"[^\w-]+", "_", title)[:60]
        path = self.directory / f"{stamp}-{safe}.md"
        path.write_text(text, encoding="utf-8")
        log.info("отчёт сохранён: %s", path)

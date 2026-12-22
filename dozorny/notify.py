from __future__ import annotations

import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path

import httpx

log = logging.getLogger("dozorny.notify")
TG_LIMIT = 4000


async def send(cfg: dict, title: str, text: str) -> None:
    """Пишет отчёт в файл и, если заданы токен и чат, в Telegram."""
    reports = Path(cfg.get("reports_dir", "reports"))
    reports.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    safe = re.sub(r"[^\w-]+", "_", title)[:60]
    path = reports / f"{stamp}-{safe}.md"
    path.write_text(text, encoding="utf-8")
    log.info("отчёт сохранён: %s", path)

    tg = cfg.get("telegram") or {}
    token = os.environ.get(tg.get("token_env", "TELEGRAM_TOKEN"), "")
    chat = os.environ.get(tg.get("chat_id_env", "TELEGRAM_CHAT_ID"), "")
    if not (token and chat):
        return
    async with httpx.AsyncClient(timeout=15) as client:
        for i in range(0, len(text), TG_LIMIT):
            r = await client.post(
                f"https://api.telegram.org/bot{token}/sendMessage",
                json={"chat_id": chat, "text": text[i : i + TG_LIMIT], "disable_web_page_preview": True},
            )
            if r.status_code != 200:
                log.error("telegram ответил %s: %s", r.status_code, r.text[:200])

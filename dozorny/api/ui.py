"""Веб-интерфейс: лента расследований, страница разбора, карта системы.

Страницы собирает сам сервис, без отдельного фронтенда и без обращений в интернет.
Всё, что пришло из логов и от модели, в страницу попадает только экранированным.
"""

from __future__ import annotations

import hashlib
import hmac
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from jinja2 import Environment, FileSystemLoader, select_autoescape

from ..core.incident import times_word
from ..wiring import Deps

HERE = Path(__file__).parent
COOKIE = "dozorny_session"
MONTHS = ["янв", "фев", "мар", "апр", "мая", "июн", "июл", "авг", "сен", "окт", "ноя", "дек"]

CONFIDENCE = {"low": "низкая", "medium": "средняя", "high": "высокая"}
VERDICT = {"correct": "верно", "partial": "частично", "wrong": "неверно", None: "не оценено"}
STAT = {
    "series": "рядов",
    "lines": "строк",
    "templates": "шаблонов",
    "events": "событий",
    "problem_pods": "проблемных подов",
    "items": "метрик",
    "problems": "проблем",
    "alerts": "алертов",
}
STATE = {
    "queued": ("Ждёт очереди", "Расследование начнётся, как только закончится предыдущее."),
    "running": ("Расследуется", "Идёт сбор данных или ждём ответ модели. Обнови страницу через минуту."),
    "failed": ("Расследование упало", "Это ошибка в самом dozorny. Причина записана в его логах."),
    "unparsed": (
        "Модель ответила не в том формате",
        "Проверить её вывод нельзя. Ниже её ответ как есть и собранные данные.",
    ),
    "llm_failed": ("Модель не ответила", "Вывода нет, но данные собраны. Они ниже."),
    "merged": (
        "Разобран вместе с другим алертом",
        "Этот алерт пришёл почти одновременно с соседним и относится к той же поломке. Отдельного отчёта у него нет.",
    ),
    "no_data": ("Данных нет", "Источники не ответили или ни один запрос не подошёл этому алерту. Подробности ниже."),
}
# метки алерта, по которым видно, о ком он
SUBJECT_LABELS = ("deployment", "statefulset", "pod", "queue", "job", "instance", "host")
HISTORY_DAYS = 30  # за сколько дней показывать прошлые случаи по такому же алерту

SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


def _when(value: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value)).astimezone(UTC)
    except ValueError:
        return None


def _stamp(value: Any) -> str:
    at = _when(value)
    return f"{at.day} {MONTHS[at.month - 1]} {at:%H:%M:%S}" if at else ""


def _clock(value: Any) -> str:
    at = _when(value)
    return f"{at:%H:%M}" if at else ""


def _state(item: dict[str, Any]) -> tuple[str, str]:
    key = item["status"] if item["status"] != "done" else item.get("result") or ""
    return STATE.get(key, ("Вывода нет", ""))


def _subject(labels: dict[str, str]) -> str:
    return next((labels[k] for k in SUBJECT_LABELS if labels.get(k)), "")


env = Environment(loader=FileSystemLoader(HERE / "templates"), autoescape=select_autoescape(["html"]))
env.filters.update(
    stamp=_stamp,
    clock=_clock,
    confidence=lambda v: CONFIDENCE.get(v, v),
    verdict=lambda v: VERDICT.get(v, v),
    stat=lambda v: STAT.get(v, v),
)


def mount_ui(app: FastAPI, deps: Deps) -> None:
    store = deps.worker.store
    # В cookie лежит не сам секрет, а его производная: по ней секрет не восстановить.
    session = hmac.new(deps.token.encode(), b"dozorny-ui-session", hashlib.sha256).hexdigest() if deps.token else ""

    def signed_in(request: Request) -> bool:
        return not session or hmac.compare_digest(request.cookies.get(COOKIE, "").encode(), session.encode())

    def page(name: str, status: int = 200, **context: Any) -> HTMLResponse:
        html = env.get_template(name).render(auth=bool(session), **context)
        return HTMLResponse(html, status_code=status, headers=SECURITY_HEADERS)

    def to(path: str) -> RedirectResponse:
        return RedirectResponse(path, status_code=303)

    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")

    @app.get("/login", include_in_schema=False)
    async def login_form(request: Request) -> Response:
        return to("/") if signed_in(request) else page("login.html", nav="", error="")

    @app.post("/login", include_in_schema=False)
    async def login(request: Request) -> Response:
        form = parse_qs((await request.body()).decode(errors="replace"))
        given = (form.get("token") or [""])[0]
        if not session or not hmac.compare_digest(given.encode(), deps.token.encode()):
            return page("login.html", status=401, nav="", error="Секрет не подошёл.")
        response = to("/")
        # SameSite=Strict не даёт чужому сайту отправить форму оценки от имени вошедшего человека
        secure = request.headers.get("x-forwarded-proto", request.url.scheme) == "https"
        response.set_cookie(COOKIE, session, httponly=True, samesite="strict", secure=secure, max_age=30 * 86400)
        return response

    @app.post("/logout", include_in_schema=False)
    async def logout() -> Response:
        response = to("/login")
        response.delete_cookie(COOKIE)
        return response

    @app.get("/", include_in_schema=False)
    async def feed(request: Request) -> Response:
        if not signed_in(request):
            return to("/login")
        items = store.recent(200)
        for item in items:
            item["subject"] = _subject(item["labels"])
            item["state"] = _state(item)[0]
        return page("feed.html", nav="feed", items=items)

    @app.get("/investigations/{investigation_id}", include_in_schema=False)
    async def investigation(investigation_id: int, request: Request) -> Response:
        if not signed_in(request):
            return to("/login")
        item = store.get(investigation_id)
        if item is None:
            return page("feed.html", status=404, nav="feed", items=[])
        item["state"], item["state_hint"] = _state(item)
        # Прошлые случаи читаются при каждом открытии: оценки дежурных к ним могли появиться позже.
        now = datetime.now(UTC)
        total, cases = store.history(item["fingerprint"], investigation_id, now - timedelta(days=HISTORY_DAYS), 5)
        return page(
            "investigation.html",
            nav="feed",
            item=item,
            past_total=total,
            past=cases,
            past_days=HISTORY_DAYS,
            past_word=times_word(total),
        )

    @app.post("/investigations/{investigation_id}/feedback", include_in_schema=False)
    async def rate(investigation_id: int, request: Request) -> Response:
        if not signed_in(request):
            return to("/login")
        form = parse_qs((await request.body()).decode(errors="replace"))
        verdict = (form.get("verdict") or [""])[0]
        comment = (form.get("comment") or [""])[0].strip()[:2000]
        if verdict in ("correct", "partial", "wrong"):
            store.add_feedback(investigation_id, verdict, comment, "", datetime.now(UTC))
        return to(f"/investigations/{investigation_id}")

    @app.get("/map", include_in_schema=False)
    async def system_map(request: Request) -> Response:
        if not signed_in(request):
            return to("/login")
        return page("map.html", nav="map", system=store.latest_map())

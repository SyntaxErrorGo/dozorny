"""Веб-интерфейс: лента расследований, страница разбора, карта системы.

Страницы собирает сам сервис, без отдельного фронтенда и без обращений в интернет.
Всё, что пришло из логов и от модели, в страницу попадает только экранированным.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, unquote

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from jinja2 import Environment, FileSystemLoader, select_autoescape

from .. import config, wiring
from ..core import changes, links, oncall
from ..core.incident import times_word
from ..wiring import Deps
from . import graph, probe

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
    "containers": "контейнеров",
    "changes": "изменений",
}
STATE = {
    "queued": (
        "Ждёт очереди",
        "Расследование начнётся, как только закончится предыдущее и пройдёт ожидание соседних алертов. "
        "Страница обновится сама.",
    ),
    "running": ("Расследуется", "Идёт сбор данных или ждём ответ модели. Страница обновится сама."),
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

# Метка содержимого стилей и скрипта: с ней браузер не показывает новую страницу со старыми стилями из кэша.
ASSETS = hashlib.sha256(b"".join(f.read_bytes() for f in sorted((HERE / "static").iterdir()))).hexdigest()[:10]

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


JOURNAL_ROWS = 500  # столько последних изменений читается для ленты на карте и на странице сервиса
NAME_COOKIE = "dozorny_name"
ACK_VIA = {"telegram": "в Telegram", "web": "в интерфейсе", "api": "через API"}
TEST_MESSAGE = "dozorny может писать сюда. Это проверочное сообщение, оно отправлено со страницы интеграций."
# Куда можно слать разбор из интерфейса: название и пояснение, где взять то, что нужно ввести.
INTEGRATIONS = {
    "telegram": (
        "Telegram",
        "Создай бота у @BotFather, он выдаст токен. Напиши боту что-нибудь (в личке нажми «Start», в группу "
        "добавь его и отправь /start) и вставь сюда один токен: чат dozorny найдёт сам. "
        "Под каждым разбором будет кнопка «Взял». Если её никто не нажал, dozorny напомнит в тот же чат, "
        "а со второго напоминания ещё и в чат старших, если он задан. "
        "Бот нужен отдельный: если его обновления забирает другая программа, кнопка не заработает.",
    ),
    "slack": (
        "Slack",
        "В настройках Slack создай входящий вебхук (Incoming Webhook) для нужного канала и вставь его адрес.",
    ),
    "mattermost": (
        "Mattermost",
        "В Mattermost: Интеграции, Входящие вебхуки. Создай вебхук для канала и вставь его адрес.",
    ),
    "email": ("Почта", "Письмо с разбором через почтовый сервер. Адресов можно несколько, через запятую."),
    "webhook": ("Свой вебхук", "На этот адрес уходит запрос POST с JSON: заголовок и текст разбора. Для своих систем."),
}


def _integration_problem(kind: str, values: dict[str, str]) -> str:
    """Чего не хватает, чтобы интеграция заработала. Пусто, если всё на месте."""
    if kind == "telegram":
        if not values.get("telegram_token") or not values.get("telegram_chat_id"):
            return "Нужны и токен бота, и номер чата."
        for key in ("telegram_chat_id", "telegram_escalation_chat_id"):
            if values.get(key) and not values[key].lstrip("-@").replace("_", "").isalnum():
                return "Номер чата это число, для группы с минусом в начале, или имя канала с собачкой."
        minutes = values.get("telegram_remind_min", "")
        if minutes and not (minutes.isdigit() and int(minutes) <= 1440):
            return "Через сколько минут напоминать: целое число от 0 до 1440. Ноль значит не напоминать."
    if kind in ("slack", "mattermost", "webhook"):
        url = values.get(f"{kind}_url", "")
        if not _is_url(url):
            return "Нужен адрес вебхука, он начинается с http:// или https://"
    if kind == "email":
        if not values.get("smtp_host") or not values.get("email_to"):
            return "Нужны адрес почтового сервера и хотя бы один получатель."
        if values.get("smtp_port") and not values["smtp_port"].isdigit():
            return "Порт почтового сервера это число, обычно 587 или 465."
        if values.get("smtp_tls") not in ("", "starttls", "ssl", "none", None):
            return "Защита соединения: starttls, ssl или none."
    return ""


def _is_url(value: str) -> bool:
    return value.startswith(("http://", "https://")) and len(value) > 10 and " " not in value


def _took(seconds: float | None) -> str:
    if seconds is None:
        return ""
    if seconds < 1:
        return "меньше секунды"
    minutes, rest = divmod(round(seconds), 60)
    return f"{minutes} мин {rest} с" if minutes else f"{rest} с"


def _between(start: Any, end: Any) -> float | None:
    a, b = _when(start), _when(end)
    return max((b - a).total_seconds(), 0.0) if a and b else None


def _trail(item: dict[str, Any]) -> dict[str, Any] | None:
    """Путь одного расследования по шагам: что делалось, сколько заняло и где споткнулось.

    Собирается из того, что уже лежит в базе. Нужен, чтобы по готовому отчёту было видно,
    где dozorny сработал, а где нет: источник не ответил, модель промолчала, цитаты не сошлись.
    """
    if item["status"] != "done" or item.get("merged_into"):
        return None
    result = item.get("result") or ""
    waited = _between(item["created_at"], item.get("started_at"))
    worked = _between(item.get("started_at"), item.get("finished_at"))
    model_s = float(item.get("llm_seconds") or 0)
    collected = max(worked - model_s, 0.0) if worked is not None else None
    sources = [ev for ev in item["evidence"] if ev["source"] != "dozorny"]
    silent = [ev for ev in sources if not ev["ok"]]

    steps: list[dict[str, Any]] = [{"name": "Алерт принят", "text": f"{_stamp(item['created_at'])} UTC", "mark": "ok"}]
    neighbours = len(item.get("merged") or [])
    steps.append(
        {
            "name": "Ожидание",
            "text": "очередь и пауза на соседние алерты"
            + (f", за это время пришло ещё {neighbours}" if neighbours else ", соседних не пришло"),
            "took": _took(waited),
            "mark": "ok",
        }
    )
    if not sources:
        collect = {"text": "ни один запрос из конфига не подошёл этому алерту по меткам", "mark": "bad"}
    elif silent:
        collect = {"text": f"не ответило источников: {len(silent)} из {len(sources)}", "mark": "bad"}
    else:
        collect = {"text": f"ответили все источники: {len(sources)}", "mark": "ok"}
    steps.append({"name": "Сбор и сжатие данных", "took": _took(collected), "sources": sources, **collect})
    if item.get("masked") is not None:
        steps.append({"name": "Маскирование", "text": f"спрятано значений: {item['masked']}", "mark": "ok"})

    if result == "no_data":
        steps.append({"name": "Модель", "text": "не вызывалась: разбирать нечего", "mark": "skip"})
    elif result == "llm_failed":
        steps.append({"name": "Модель", "text": f"{item.get('model') or ''} не ответила", "mark": "bad"})
    else:
        tokens = f", токены {item['prompt_tokens']}+{item['completion_tokens']}" if item.get("prompt_tokens") else ""
        steps.append(
            {
                "name": "Модель",
                "text": f"{item.get('model') or ''}, запрос {item.get('prompt_version') or ''}{tokens}",
                "took": _took(model_s),
                "mark": "ok",
            }
        )

    diagnosis = item.get("diagnosis")
    if diagnosis:
        claims = diagnosis.get("evidence") or []
        found = sum(1 for c in claims if c.get("verified"))
        text = f"цитат найдено в данных: {found} из {len(claims)}" if claims else "модель не привела ни одной цитаты"
        text += f", проверок из плейбука выбрано: {len(item.get('checks') or [])}"
        steps.append(
            {"name": "Проверка ответа", "text": text, "mark": "ok" if claims and found == len(claims) else "bad"}
        )
    elif result == "unparsed":
        steps.append({"name": "Проверка ответа", "text": "ответ не в том формате, проверить нельзя", "mark": "bad"})
    else:
        steps.append({"name": "Проверка ответа", "text": "проверять нечего", "mark": "skip"})

    total = _between(item["created_at"], item.get("finished_at"))
    done_at = f"{_stamp(item.get('finished_at'))} UTC"
    steps.append({"name": "Отчёт готов", "text": done_at, "took": _took(total), "mark": "ok"})

    # полоса времени: доли ожидания, сбора и модели. В процентах, чтобы рисовать без встроенных стилей.
    parts = [
        ("wait", "ожидание", waited or 0.0),
        ("collect", "сбор данных", collected or 0.0),
        ("model", "модель", model_s),
    ]
    whole = sum(p[2] for p in parts)
    bar, x = [], 0.0
    for key, name, seconds in parts:
        if not seconds:
            continue  # шага не было, например модель не вызывалась
        width = round(seconds / whole * 100, 2) if whole else 0.0
        bar.append({"key": key, "name": name, "x": round(x, 2), "width": width, "took": _took(seconds)})
        x += width
    return {"steps": steps, "bar": bar if whole else []}


BARS = {"high": "▮▮▮", "medium": "▮▮▯", "low": "▮▯▯"}
MARKS = {"correct": "✓", "partial": "≈", "wrong": "✗", None: "·"}


def _glyph(item: dict[str, Any]) -> tuple[str, str, str]:
    """Итог расследования словами для плашки: подпись, класс для цвета и пояснение в подсказке."""
    if item["status"] in ("queued", "running"):
        return "Разбирается", "busy", "dozorny собирает данные или ждёт ответ модели"
    if item["status"] == "failed":
        return "Сбой расследования", "bad", "ошибка в самом dozorny, причина в его логах"
    if item.get("merged_into"):
        return "Разобран с соседним", "none", "алерт той же поломки, отчёт у них общий"
    if not item.get("cause"):
        return _state(item)[0], "none", _state(item)[1]
    total, found = item.get("quotes_total", 0), item.get("quotes_verified", 0)
    if total and found == total:
        return "Причина найдена", "sure", "все доказательства модели нашлись в собранных данных"
    if found:
        return "Есть сомнения", "doubt", "часть доказательств модели в собранных данных не нашлась"
    return "Не подтверждено", "bad", "ни одно доказательство модели в собранных данных не нашлось"


def _trust(item: dict[str, Any]) -> dict[str, Any]:
    """Насколько выводу можно верить, словами: что показала проверка цитат и что модель говорит о себе сама."""
    diagnosis = item.get("diagnosis") or {}
    total, found = item["quotes_total"], item["quotes_verified"]
    confidence = diagnosis.get("confidence") or ""
    if not total:
        tone, title = "bad", "Доказательств нет"
        text = "Модель не привела ни одной цитаты, проверить её вывод нечем."
    elif not found:
        tone, title = "bad", "Не верь на слово"
        text = f"Ни одна цитата из {total} в собранных данных не нашлась. Вывод может быть выдумкой."
    elif found < total:
        tone, title = "doubt", "Проверь сам"
        text = f"В собранных данных нашлись не все цитаты: {found} из {total}. Остальное модель могла додумать."
    else:
        # Найденная цитата значит, что факт настоящий. Верно ли из фактов выведена причина, говорит строка ниже.
        tone, title = "sure", "Вывод опирается на настоящие данные"
        text = f"Все цитаты нашлись в собранных данных: {found} из {total}."
    silent = [ev["source"] for ev in item["evidence"] if not ev["ok"]]
    return {
        "tone": tone,
        "title": title,
        "text": text,
        "confidence": confidence,
        "reason": diagnosis.get("confidence_reason") or "",
        "marks": [bool(c.get("verified")) for c in diagnosis.get("evidence") or []][:12],
        "silent": silent,
    }


def _changes_before(item: dict[str, Any]) -> list[dict[str, str]]:
    """Что менялось в системе перед алертом. Берётся из тех же данных, что видела модель: строки «время имя: что»."""
    found = []
    for ev in item["evidence"]:
        if ev["source"] != changes.SOURCE or ev["title"] != changes.TITLE:
            continue
        for line in ev["text"].splitlines():
            clock, _, rest = line.partition(" ")
            name, _, text = rest.partition(": ")
            found.append({"clock": clock, "name": name if text else "", "text": text or rest})
    return found


def _journal(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Журнал изменений для показа: свежее сверху, подряд идущие одинаковые строки свёрнуты в одну.

    Сервис, который падает и поднимается по кругу, пишет «перезапущен» раз в минуту. Сотня таких строк
    прячет всё остальное, а одна строка «перезапущен, 100 раз» говорит то же самое.
    """
    folded: list[dict[str, Any]] = []
    for row in reversed(rows):
        last = folded[-1] if folded else None
        same = last and (last["namespace"], last["name"], last["text"]) == (row["namespace"], row["name"], row["text"])
        if last and same:
            last["times"] += 1
            last["since"] = row["at"]  # идём от свежих к старым: это самое раннее из подряд идущих
        else:
            folded.append({**row, "times": 1, "since": row["at"]})
    return folded


def _place(system: Any, labels: dict[str, str], now: datetime) -> dict[str, Any] | None:
    """Сервис из алерта на карте системы: он сам и те, к кому он обращается, с их состоянием сейчас."""
    if system is None:
        return None
    keys = list(graph.incidents_by_service(system, [{"labels": labels}]))
    if not keys:
        return None
    namespace, name = keys[0]
    nodes = {n["name"]: n for g in graph.view(system, [], now) if g["namespace"] == namespace for n in g["nodes"]}
    node = nodes.get(name)
    if node is None:
        return None
    return {"node": node, "needs": [nodes[d] for d in node["needs"] if d in nodes]}


def _plural(n: int, one: str, few: str, many: str) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return one
    return few if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14) else many


def _quotes(found: int, total: int) -> str:
    """Цитаты квадратами: закрашенный найден в данных, пустой нет. Длинный ряд обрезается."""
    found, total = min(found, 8), min(total, 8)
    return "■" * found + "□" * (total - found)


def _ago(then: Any, now: datetime) -> str:
    at = _when(then)
    if at is None:
        return ""
    seconds = max((now - at).total_seconds(), 0)
    if seconds < 90:
        return "минуту"
    if seconds < 5400:
        return f"{round(seconds / 60)} мин"
    if seconds < 129600:
        return f"{round(seconds / 3600)} ч"
    return f"{round(seconds / 86400)} дн"


def _watch(items: list[dict[str, Any]], now: datetime) -> dict[str, str]:
    """Чем dozorny занят прямо сейчас. Это подпись под глазом и его настроение."""
    busy = [i for i in items if i["status"] in ("queued", "running")]
    if busy:
        more = f", в очереди ещё {len(busy) - 1}" if len(busy) > 1 else ""
        return {"mood": "busy", "text": f"Сейчас разбирается №{busy[-1]['id']}{more}"}
    if items:
        return {"mood": "watch", "text": f"Сейчас тихо, последний алерт был {_ago(items[0]['created_at'], now)} назад"}
    return {"mood": "watch", "text": "Алертов ещё не было"}


# Важность берётся из метки severity, как её прислал мониторинг. Разные системы называют уровни по-разному.
SEVERITY = {
    "critical": 0, "disaster": 0, "fatal": 0, "page": 0,
    "high": 1, "error": 1, "major": 1,
    "warning": 2, "average": 2, "medium": 2, "minor": 2,
    "info": 3, "low": 3, "information": 3, "none": 3,
}  # fmt: skip
SEVERITY_NAMES = ["Критичный", "Высокая важность", "Средняя важность", "Низкая важность"]


def _severity(labels: dict[str, str]) -> dict[str, Any]:
    rank = SEVERITY.get((labels.get("severity") or labels.get("priority") or "").strip().lower())
    if rank is None:
        return {"rank": 4, "name": "", "raw": labels.get("severity", "")}
    return {"rank": rank, "name": SEVERITY_NAMES[rank], "raw": labels.get("severity", "")}


def _title(name: str, annotations: dict[str, str]) -> str:
    """Название алерта для человека: описание из мониторинга, а если его нет, само имя правила."""
    for key in ("summary", "description"):
        text = (annotations.get(key) or "").strip()
        if text:
            return text
    return name


def _found(item: dict[str, Any], query: str) -> bool:
    if not query:
        return True
    hay = " ".join([item["alert_name"], item["title"], item.get("cause") or "", *item["labels"].values()])
    return all(word in hay.lower() for word in query.lower().split())


def _decorate(item: dict[str, Any]) -> None:
    item["title"] = _title(item["alert_name"], item.get("annotations") or {})
    item["severity"] = _severity(item["labels"])
    item["subject"] = _subject(item["labels"])
    item["state"] = _state(item)[0]
    item["duty"] = _duty(item)
    item["glyph"], item["glyph_class"], item["glyph_title"] = _glyph(item)
    item["quotes"] = _quotes(item["quotes_verified"], item["quotes_total"])
    item["took"] = _took(_between(item["created_at"], item["finished_at"])) if item["finished_at"] else ""
    at = _when(item["created_at"])
    item["day"] = f"{at.day} {MONTHS[at.month - 1]}" if at else ""
    item["clock"] = f"{at:%H:%M:%S}" if at else ""


def _feed(
    items: list[dict[str, Any]], show: str, now: datetime, query: str = "", by_severity: bool = False
) -> dict[str, Any]:
    """Всё, что нужно ленте: строки по дням, соседние алерты внутри своего расследования, сводка, отбор."""
    for item in items:
        _decorate(item)
    by_id = {i["id"]: i for i in items}
    for item in items:
        item.setdefault("joined", [])
    lone = []  # присоединённые алерты, чьё расследование не попало в список
    for item in reversed(items):
        leader = by_id.get(item["merged_into"]) if item["merged_into"] else None
        if leader is not None:
            leader["joined"].append(item)
        elif item["merged_into"]:
            lone.append(item["id"])
    rows = [
        i
        for i in items
        if (not i["merged_into"] or i["id"] in lone)
        and _matches(i, show)
        # ищем и по соседним алертам той же поломки: они живут внутри карточки
        and (_found(i, query) or any(_found(j, query) for j in i["joined"]))
    ]
    if by_severity:
        # сначала самое важное, внутри одной важности свежее выше. Сортировка устойчивая, порядок по времени уже есть.
        rows.sort(key=lambda i: i["severity"]["rank"])
    days: list[dict[str, Any]] = []
    for row in rows:
        if not days or days[-1]["day"] != row["day"]:
            days.append({"day": row["day"], "rows": []})
        days[-1]["rows"].append(row)
    own = [i for i in items if not i["merged_into"]]
    return {
        "days": days,
        "rows": rows,
        "total": len(items),
        "summary": _summary(items),
        "strip": list(reversed(own[:48])),  # слева старые, справа свежие, как в логе
        "filters": [
            {"key": key, "name": name, "count": sum(1 for i in own if _matches(i, key))}
            for key, name in FILTERS.items()
        ],
        "show": show,
        "query": query,
        "by_severity": by_severity,
        "watch": _watch(items, now),
    }


FILTERS = {
    "": "Все",
    "untaken": "Никто не взял",
    "silent": "Без вывода",
    "doubt": "Есть сомнения",
    "unrated": "Не оценены",
    "wrong": "Оценены как ошибка",
}


def _duty(item: dict[str, Any]) -> str:
    """Кто занимается расследованием: taken, waiting (отчёт ушёл дежурным, никто не взял) или пусто."""
    if item.get("ack_by"):
        return "taken"
    return "waiting" if item.get("paged_at") and not item.get("resolved_at") else ""


def _matches(item: dict[str, Any], show: str) -> bool:
    if show == "untaken":
        return _duty(item) == "waiting"
    if show == "silent":
        return item["status"] == "done" and not item["merged_into"] and not item["cause"]
    if show == "doubt":
        return bool(item["quotes_total"] > item["quotes_verified"])
    if show == "unrated":
        return bool(item["cause"]) and not item["verdict"]
    if show == "wrong":
        return item["verdict"] in ("wrong", "partial")
    return True


def _summary(items: list[dict[str, Any]]) -> dict[str, int]:
    """Сводка по ленте. Считается по тому же списку, что показан, без отдельных запросов в базу."""
    own = [i for i in items if not i["merged_into"]]
    return {
        "alerts": len(items),
        "incidents": len(own),
        "concluded": sum(1 for i in own if i["cause"]),
        "quotes": sum(i["quotes_total"] for i in own),
        "quotes_found": sum(i["quotes_verified"] for i in own),
        "correct": sum(1 for i in own if i["verdict"] == "correct"),
        "partial": sum(1 for i in own if i["verdict"] == "partial"),
        "wrong": sum(1 for i in own if i["verdict"] == "wrong"),
    }


env = Environment(loader=FileSystemLoader(HERE / "templates"), autoescape=select_autoescape(["html"]))
env.filters.update(
    bars=lambda v: BARS.get(v, ""),
    plural=_plural,
    mark=lambda v: MARKS.get(v, "·"),
    stamp=_stamp,
    clock=_clock,
    confidence=lambda v: CONFIDENCE.get(v, v),
    verdict=lambda v: VERDICT.get(v, v),
    stat=lambda v: STAT.get(v, v),
    cap=lambda v: str(v)[:1].upper() + str(v)[1:],  # capitalize из jinja портит имена вроде StatefulSet
)


def mount_ui(app: FastAPI, deps: Deps) -> None:
    store = deps.worker.store
    # В cookie лежит не сам секрет, а его производная: по ней секрет не восстановить.
    session = hmac.new(deps.token.encode(), b"dozorny-ui-session", hashlib.sha256).hexdigest() if deps.token else ""

    def signed_in(request: Request) -> bool:
        return not session or hmac.compare_digest(request.cookies.get(COOKIE, "").encode(), session.encode())

    def page(name: str, status: int = 200, **context: Any) -> HTMLResponse:
        html = env.get_template(name).render(auth=bool(session), assets=ASSETS, **context)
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

    def addresses() -> dict[str, str]:
        """Адреса для формы подключения: введённые раньше, а где их нет, те, с которыми сервис работает сейчас."""
        given = config.saved_setup()
        given.setdefault("llm_base_url", "")
        given["llm_base_url"] = given.get("llm_base_url") or deps.llm_base_url
        given["llm_model"] = given.get("llm_model") or deps.worker.reasoner.model
        return given

    def setup_page(given: dict[str, str], probes: list[probe.Probe], note: str = "", status: int = 200) -> Response:
        return page(
            "setup.html",
            status=status,
            nav="setup",
            form=given,
            probes=probes,
            note=note,
            origin=deps.origin,
            locked=deps.origin in ("file", "env"),
            sources=[c.name for c in deps.worker.collectors],
            polling=bool(deps.feeds),
        )

    def integrations_page(note: str = "", ok: bool = True, kind: str = "", status: int = 200) -> Response:
        saved = config.saved_integrations()
        from_config = {n.name for n in deps.config_notifiers}
        cards = []
        for key, (title, hint) in INTEGRATIONS.items():
            fields = config.INTEGRATION_FIELDS[key]
            cards.append(
                {
                    "key": key,
                    "title": title,
                    "hint": hint,
                    "on": any(n.name == key for n in deps.worker.notifiers),
                    "from_config": key in from_config,
                    # секреты на страницу не возвращаются: показываем только, что они заданы
                    "values": {f: ("" if f in config.INTEGRATION_SECRETS else saved.get(f, "")) for f in fields},
                    "kept": [f for f in fields if f in config.INTEGRATION_SECRETS and saved.get(f)],
                }
            )
        return page("integrations.html", status=status, nav="integrations", cards=cards, note=note, ok=ok, kind=kind)

    @app.get("/integrations", include_in_schema=False)
    async def integrations(request: Request) -> Response:
        if not signed_in(request):
            return to("/login")
        return integrations_page()

    @app.post("/integrations", include_in_schema=False)
    async def integrations_save(request: Request) -> Response:
        if not signed_in(request):
            return to("/login")
        raw = parse_qs((await request.body()).decode(errors="replace"), keep_blank_values=True)
        kind = (raw.get("kind") or [""])[0]
        action = (raw.get("action") or ["save"])[0]
        if kind not in config.INTEGRATION_FIELDS:
            return integrations_page("Такой интеграции нет.", ok=False, status=422)
        saved = config.saved_integrations()
        fields = config.INTEGRATION_FIELDS[kind]
        if action == "remove":
            config.save_integrations({k: v for k, v in saved.items() if k not in fields})
            wiring.apply_integrations(deps)
            return integrations_page("Отключено.", kind=kind)
        for name in fields:
            value = (raw.get(name) or [""])[0].strip()[:500]
            if value or name not in config.INTEGRATION_SECRETS:
                saved[name] = value  # пустое поле секрета значит «оставить как было»
        if kind == "telegram" and saved.get("telegram_token") and not saved.get("telegram_chat_id"):
            # Номер чата не вписан: спрашиваем у Telegram, где этот бот есть. Искать его руками незачем.
            try:
                chats = await wiring.telegram_chats(saved["telegram_token"])
            except Exception as exc:
                reason = str(exc).splitlines()[0][:300] if str(exc) else type(exc).__name__
                return integrations_page(f"Не получилось найти чат: {reason}", ok=False, kind=kind, status=422)
            # Telegram токен принял, значит, он рабочий: запоминаем его, чтобы не вставлять второй раз.
            # Без номера чата настройка неполная и никуда не шлёт.
            config.save_integrations({**saved, "telegram_chat_id": ""})
            if not chats:
                return integrations_page(
                    "Токен принят и сохранён. Бот пока ни с кем не говорил: открой его в Telegram и нажми «Start», "
                    "а для группы добавь его туда и отправь /start. Потом нажми кнопку ещё раз, токен вставлять "
                    "заново не надо.",
                    ok=False,
                    kind=kind,
                    status=422,
                )
            if len(chats) > 1:
                listed = "; ".join(f"{number} ({name})" for number, name in chats[:8])
                return integrations_page(
                    f"Токен принят и сохранён. Бот есть в нескольких чатах: {listed}. Впиши номер нужного.",
                    ok=False,
                    kind=kind,
                    status=422,
                )
            saved["telegram_chat_id"] = chats[0][0]
        problem = _integration_problem(kind, saved)
        if problem:
            return integrations_page(problem, ok=False, kind=kind, status=422)
        # Сначала пробуем отправить, и только если получилось, сохраняем: нерабочая настройка
        # иначе молча терялa бы каждый отчёт.
        (channel,) = [n for n in wiring.build_integrations({k: saved.get(k, "") for k in fields}) if n.name == kind]
        try:
            await channel.send("Проверка связи", TEST_MESSAGE)
        except Exception as exc:
            reason = str(exc).splitlines()[0][:300] if str(exc) else type(exc).__name__
            return integrations_page(
                f"Не подключено, проверочное сообщение не ушло: {reason}", ok=False, kind=kind, status=422
            )
        config.save_integrations(saved)
        wiring.apply_integrations(deps)
        return integrations_page("Подключено, проверочное сообщение отправлено.", kind=kind)

    async def alive() -> list[probe.Probe]:
        """Отвечают ли прямо сейчас источники, с которыми сервис работает, и модель.

        Без этого страница при настройке через конфиг была тупиком из одной строки, а узнать, что Loki
        или модель отвалились, можно было только из отчёта с дырой.
        """
        checks, seen = [], set()
        for collector in deps.worker.collectors:
            check = getattr(probe, collector.name, None)
            url = getattr(collector, "url", "")
            if check is None or not url or (collector.name, url) in seen:
                continue  # один и тот же адрес бывает подключён дважды, с разными запросами
            seen.add((collector.name, url))
            checks.append(check(url))
        if deps.llm_base_url:
            checks.append(probe.model(deps.llm_base_url, deps.worker.reasoner.model))
        return list(await asyncio.gather(*checks))

    @app.get("/setup", include_in_schema=False)
    async def setup_form(request: Request) -> Response:
        if not signed_in(request):
            return to("/login")
        return setup_page(addresses(), [] if deps.origin == "empty" else await alive())

    @app.post("/setup", include_in_schema=False)
    async def setup(request: Request) -> Response:
        if not signed_in(request):
            return to("/login")
        if deps.origin in ("file", "env"):
            return to("/setup")  # адреса заданы снаружи, с экрана их не меняют
        raw = parse_qs((await request.body()).decode(errors="replace"))
        given = {k: (raw.get(k) or [""])[0].strip().rstrip("/")[:300] for k in config.SETUP_FIELDS}
        given["llm_base_url"] = given["llm_base_url"] or deps.llm_base_url
        given["llm_model"] = given["llm_model"] or deps.worker.reasoner.model
        if not given["prometheus"]:
            return setup_page(given, [], "Нужен хотя бы адрес Prometheus: без него неоткуда брать алерты.", 422)
        urls = ("prometheus", "loki", "opensearch", "docker", "llm_base_url")
        wrong = [k for k in urls if given[k] and not _is_url(given[k])]
        if wrong:
            return setup_page(given, [], "Адрес должен начинаться с http:// или https://", 422)

        checks = [probe.prometheus(given["prometheus"])]
        if given["loki"]:
            checks.append(probe.loki(given["loki"]))
        if given["opensearch"]:
            checks.append(probe.opensearch(given["opensearch"]))
        if given["docker"]:
            checks.append(probe.docker(given["docker"]))
        checks.append(probe.model(given["llm_base_url"], given["llm_model"]))
        probes = list(await asyncio.gather(*checks))
        # Источники должны ответить все. Модель может быть временно выключена: без неё отчёты приходят
        # с собранными данными, но без вывода, поэтому её молчание подключению не мешает.
        if not all(p.ok for p in probes if p.name != "Модель"):
            return setup_page(
                given, probes, "Не подключено: исправь адреса, которые не ответили, или очисти поле.", 422
            )
        config.save_setup(given)
        wiring.reconfigure(deps, config.load())
        if deps.reload is not None:
            await deps.reload()
        return setup_page(given, probes, "Подключено.")

    @app.get("/", include_in_schema=False)
    async def feed(request: Request) -> Response:
        if not signed_in(request):
            return to("/login")
        if deps.origin == "empty":
            return to("/setup")  # подключать ещё нечего: первым делом спрашиваем адрес
        show = request.query_params.get("show", "")
        show = show if show in FILTERS else ""
        query = request.query_params.get("q", "").strip()[:100]
        by_severity = request.query_params.get("sort") == "severity"
        return page("feed.html", nav="feed", **_feed(store.recent(200), show, datetime.now(UTC), query, by_severity))

    @app.get("/investigations/{investigation_id}", include_in_schema=False)
    async def investigation(investigation_id: int, request: Request) -> Response:
        if not signed_in(request):
            return to("/login")
        item = store.get(investigation_id)
        if item is None:
            empty = _feed([], "", datetime.now(UTC))
            return page("feed.html", status=404, nav="feed", missing=investigation_id, **empty)
        item["state"], item["state_hint"] = _state(item)
        claims = (item.get("diagnosis") or {}).get("evidence") or []
        item["quotes_total"], item["quotes_verified"] = len(claims), sum(1 for c in claims if c.get("verified"))
        item["cause"] = (item.get("diagnosis") or {}).get("cause")
        item["glyph"], item["glyph_class"], item["glyph_title"] = _glyph(item)
        item["quotes"] = _quotes(item["quotes_verified"], item["quotes_total"])
        item["took"] = _took(_between(item["created_at"], item.get("finished_at"))) if item.get("finished_at") else ""
        # строка из данных, на которую опирается вывод: первая цитата, которая нашлась
        item["key_quote"] = next((c["quote"] for c in claims if c.get("verified") and c.get("quote")), "")
        item["verdict"] = item["feedback"][-1]["verdict"] if item["feedback"] else None
        item["title"] = _title(item["alert_name"], item["alert"].get("annotations") or {})
        item["severity"] = _severity(item["alert"]["labels"])
        item["duty"] = _duty(item)
        item["ack_where"] = ACK_VIA.get(item.get("ack_via") or "", "")
        # Прошлые случаи читаются при каждом открытии: оценки дежурных к ним могли появиться позже.
        now = datetime.now(UTC)
        total, cases = store.history(item["fingerprint"], investigation_id, now - timedelta(days=HISTORY_DAYS), 5)
        system = links.current_map(store)
        trail = _trail(item)
        return page(
            "investigation.html",
            nav="feed",
            item=item,
            trail=trail,
            trail_bad=sum(1 for step in trail["steps"] if step["mark"] == "bad") if trail else 0,
            trust=_trust(item),
            changed=_changes_before(item),
            place=_place(system, item["alert"]["labels"], now),
            has_map=system is not None,
            past_total=total,
            past=cases,
            past_days=HISTORY_DAYS,
            past_word=times_word(total),
            # имя из прошлого раза: в интерфейсе нет учёток, а вводить его на каждый алерт незачем
            my_name=unquote(request.cookies.get(NAME_COOKIE, ""))[: oncall.NAME_LIMIT],
        )

    @app.post("/investigations/{investigation_id}/ack", include_in_schema=False)
    async def take(investigation_id: int, request: Request) -> Response:
        if not signed_in(request):
            return to("/login")
        form = parse_qs((await request.body()).decode(errors="replace"))
        who = oncall.clean_name((form.get("who") or [""])[0])
        response = to(f"/investigations/{investigation_id}")
        if who:
            pagers = oncall.pagers_of(deps.worker.notifiers)
            await oncall.take_here(store, pagers, investigation_id, who, "web", datetime.now(UTC))
            response.set_cookie(NAME_COOKIE, quote(who), max_age=365 * 86400, httponly=True, samesite="strict")
        return response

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
        system = links.current_map(store)
        if system is None:
            return page("map.html", nav="map", system=None, groups=[], changes=[])
        now = datetime.now(UTC)
        groups = graph.view(system, store.recent(200), now)
        return page(
            "map.html",
            nav="map",
            system=system.to_json(),
            groups=groups,
            head=graph.headline(groups),
            changes=_journal(store.changes(now - timedelta(hours=24), limit=JOURNAL_ROWS)),
        )

    @app.get("/service", include_in_schema=False)
    async def service(request: Request) -> Response:
        if not signed_in(request):
            return to("/login")
        namespace, name = request.query_params.get("ns", ""), request.query_params.get("name", "")
        system = links.current_map(store)
        component = system.component(namespace, name) if system else None
        if system is None or component is None:
            return to("/map")
        now = datetime.now(UTC)
        items = graph.incidents_by_service(system, store.recent(200)).get((namespace, name), [])
        for item in items:
            _decorate(item)
        peers = [c for c in system.components if c.namespace == namespace]
        (group,) = [g for g in graph.view(system, store.recent(200), now) if g["namespace"] == namespace]
        nodes = {n["name"]: n for n in group["nodes"]}
        node = nodes[name]
        return page(
            "service.html",
            nav="map",
            c=component,
            node=node,
            group=group["title"],
            needs=[
                {
                    "name": d,
                    "href": graph.href(namespace, d) if system.component(namespace, d) else "",
                    "seen": component.learned.get(d, ""),
                    "node": nodes.get(d),
                }
                for d in component.depends_on
            ],
            needed_by=[
                {"name": p.name, "href": graph.href(namespace, p.name), "node": nodes.get(p.name)}
                for p in peers
                if name in p.depends_on
            ],
            incidents=items[:20],
            changes=_journal(store.changes(now - timedelta(days=7), limit=JOURNAL_ROWS, service=(namespace, name))),
            exporter=graph.exporter_hint(component.images) if not component.metrics_jobs else "",
        )

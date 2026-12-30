"""Карта как схема: где на листе стоит каждый сервис, как идут стрелки и что с сервисом сейчас.

Здесь только расчёт. Как это выглядит, решают шаблон map.html и стили.
Раскладка слоями: слева те, от кого никто не зависит (обычно входные сервисы), правее те, к кому они обращаются.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from itertools import pairwise
from typing import Any
from urllib.parse import urlencode

from ..core.models import Alert
from ..core.sysmap import DOCKER_KIND, HOST_KIND, K8S_NODE_KIND, LOGS_ONLY, SEEN_IN_LOGS, ZABBIX_HOST_KIND, SystemMap

# Размеры подобраны так, чтобы схема из трёх слоёв помещалась в окно шириной около 800 точек без прокрутки.
NODE_W, NODE_H, GAP_X, GAP_Y, PAD = 196, 58, 66, 16, 22
LANE_H = 10  # высота пустой дорожки под стрелку, которая проходит через слой насквозь
NAME_FITS = 16  # столько знаков имени помещается в плашку сервиса, остальное уходит в подсказку
ALERT_FRESH = timedelta(minutes=15)  # сколько после алерта сервис считается «горящим»
ALERT_RECENT = timedelta(hours=24)

# Вид сервиса одним словом для подписи и для цвета. Ключ попадает в класс: kind-docker, kind-k8s и так далее.
KINDS = {
    DOCKER_KIND: ("docker", "Docker"),
    "Deployment": ("k8s", "Deployment"),
    "StatefulSet": ("k8s", "StatefulSet"),
    "DaemonSet": ("k8s", "DaemonSet"),
    "job в Prometheus": ("job", "Prometheus"),
    LOGS_ONLY: ("logs", "только логи"),
    SEEN_IN_LOGS: ("seen", "замечен в логах"),
    HOST_KIND: ("host", "сервер"),
    K8S_NODE_KIND: ("host", "узел кластера"),
    ZABBIX_HOST_KIND: ("host", "хост Zabbix"),
}
# Подписи к цветам на карте: как вид называется и откуда dozorny о таком сервисе узнал.
LEGEND = {
    "docker": ("Docker", "контейнер, о котором рассказал Docker"),
    "k8s": ("Kubernetes", "Deployment, StatefulSet или DaemonSet из кластера"),
    "job": ("Prometheus", "job, который опрашивает Prometheus"),
    "host": ("Сервер", "машина: сервер с node_exporter, узел Kubernetes или хост из Zabbix"),
    "logs": ("Только логи", "сервис пишет логи, но больше о нём ничего не известно"),
    "seen": ("Замечен в логах", "сам не виден, но к нему кто-то обращался и получил ошибку"),
    "other": ("Другое", "вид, которого dozorny не знает"),
}
# Чем опрашивать сервис, если мониторинг его не видит. Подсказка по имени образа.
EXPORTERS = {
    "postgres": "postgres_exporter",
    "mysql": "mysqld_exporter",
    "mariadb": "mysqld_exporter",
    "redis": "redis_exporter",
    "mongo": "mongodb_exporter",
    "nginx": "nginx-prometheus-exporter",
    "rabbitmq": "встроенный плагин rabbitmq_prometheus",
    "kafka": "kafka_exporter",
    "elasticsearch": "elasticsearch_exporter",
    "opensearch": "elasticsearch_exporter",
    "memcached": "memcached_exporter",
}


def kind_of(kind: str) -> tuple[str, str]:
    if kind in KINDS:
        return KINDS[kind]
    return ("k8s", kind.split(",")[0]) if "метрикам" in kind and "контейнер" not in kind else ("other", kind)


def href(namespace: str, name: str) -> str:
    return "/service?" + urlencode({"ns": namespace, "name": name})


def layout(names: list[str], edges: list[tuple[str, str]]) -> dict[str, Any]:
    """Координаты сервисов и пути стрелок. edges: (кто, к кому обращается).

    На схему попадают только сервисы со связями. Остальные возвращаются списком loose:
    страница ставит их отдельной сеткой, которая сама переносится под ширину экрана.
    """
    linked = sorted({n for edge in edges for n in edge})
    depth = dict.fromkeys(linked, 0)
    for _ in range(len(linked)):  # столько проходов хватает любой цепочке, а кольцо зависимостей не зациклит
        for a, b in edges:
            if depth[b] < depth[a] + 1 <= len(linked) - 1:
                depth[b] = depth[a] + 1

    # В слое стоят сервисы и «дорожки». Дорожка это пустое место под стрелку, которая идёт через слой насквозь:
    # без неё стрелка прошла бы за чужим сервисом, и казалось бы, что она из него выходит.
    Lane = tuple[str, str, int]  # чья стрелка и через какой слой она идёт
    Slot = str | Lane
    columns: dict[int, list[Slot]] = {}
    for name in linked:
        columns.setdefault(depth[name], []).append(name)
    lanes: dict[tuple[str, str], list[Lane]] = {}
    before: dict[Slot, list[Slot]] = {}
    after: dict[Slot, list[Slot]] = {}
    for a, b in edges:
        if depth[b] <= depth[a]:
            continue  # стрелка назад: она огибает схему снизу, дорожки ей не нужны
        chain: list[Lane] = [(a, b, d) for d in range(depth[a] + 1, depth[b])]
        for lane in chain:
            columns.setdefault(lane[2], []).append(lane)
        lanes[(a, b)] = chain
        steps: list[Slot] = [a, *chain, b]
        for upper, lower in pairwise(steps):
            before.setdefault(lower, []).append(upper)
            after.setdefault(upper, []).append(lower)

    def tall(slot: Slot) -> int:
        return NODE_H if isinstance(slot, str) else LANE_H

    def key(slot: Slot) -> tuple[bool, str]:
        return (not isinstance(slot, str), str(slot))

    height = {d: sum(tall(slot) + GAP_Y for slot in column) - GAP_Y for d, column in columns.items()}
    tallest = max(height.values(), default=0)
    top: dict[Slot, int] = {}

    def settle(d: int) -> None:
        y = PAD + (tallest - height[d]) // 2  # короткий слой стоит по центру высокого
        for slot in columns[d]:
            top[slot] = y
            y += tall(slot) + GAP_Y

    def middle(slot: Slot) -> int:
        return top[slot] + tall(slot) // 2

    for d, column in columns.items():
        column.sort(key=key)
        settle(d)
    # Каждый слой встаёт напротив своих соседей: сначала смотрим на тех, кто слева, потом на тех, кто справа,
    # и ещё раз слева. Так стрелки меньше пересекаются.
    for near, order in ((before, sorted(columns)), (after, sorted(columns, reverse=True)), (before, sorted(columns))):
        for d in order:

            def anchor(slot: Slot, near: dict[Slot, list[Slot]] = near) -> tuple[float, tuple[bool, str]]:
                seen = [middle(other) for other in near.get(slot, [])]
                return (sum(seen) / len(seen) if seen else float(middle(slot)), key(slot))

            columns[d].sort(key=anchor)
            settle(d)

    def left(d: int) -> int:
        return PAD + d * (NODE_W + GAP_X)

    paths = []
    loops = False
    for a, b in edges:
        if (a, b) in lanes:  # обычная стрелка слева направо, через дорожки в промежуточных слоях
            points = [(left(depth[a]) + NODE_W, middle(a))]
            for lane in lanes[(a, b)]:
                points += [(left(lane[2]), middle(lane)), (left(lane[2]) + NODE_W, middle(lane))]
            points.append((left(depth[b]) - 3, middle(b)))
            curve = f"M{points[0][0]},{points[0][1]}"
            for i in range(1, len(points), 2):
                (sx, sy), (ex, ey) = points[i - 1], points[i]
                bend = (ex - sx) // 2
                curve += f" C{sx + bend},{sy} {ex - bend},{ey} {ex},{ey}"
                if i + 1 < len(points):
                    curve += f" L{points[i + 1][0]},{points[i + 1][1]}"
        else:  # стрелка назад или в том же слое: огибает снизу
            sx, sy = left(depth[a]) + NODE_W // 2, top[a] + NODE_H
            ex, ey = left(depth[b]) + NODE_W // 2, top[b] + NODE_H + 3
            low = max(sy, ey) + 30
            curve = f"M{sx},{sy} C{sx},{low} {ex},{low} {ex},{ey}"
            loops = True
        paths.append({"source": a, "target": b, "d": curve})
    return {
        "place": {name: (left(depth[name]), top[name]) for name in linked},
        "edges": paths,
        "loose": sorted(n for n in names if n not in depth),
        "width": PAD * 2 + len(columns) * (NODE_W + GAP_X) - GAP_X if columns else 0,
        # петле под нижним рядом нужно место, иначе она уйдёт за край листа
        "height": PAD * 2 + tallest + (12 if loops else 0) if columns else 0,
    }


def incidents_by_service(
    system_map: SystemMap, items: list[dict[str, Any]]
) -> dict[tuple[str, str], list[dict[str, Any]]]:
    """Какие расследования относятся к какому сервису карты."""
    found: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for item in items:
        labels = item.get("labels") or {}
        subjects = Alert("", "", labels, {}, datetime.min, "").subject_values()
        home = system_map.home(labels, subjects)
        job = labels.get("job")
        for c in system_map.components:
            if c.namespace == home and (c.name in subjects or (job and job in c.metrics_jobs)):
                found.setdefault((c.namespace, c.name), []).append(item)
    return found


def _state(component: Any, mine: list[dict[str, Any]], now: datetime) -> tuple[str, str]:
    """Состояние сервиса одним словом для цвета и фразой для человека."""
    fresh = [i for i in mine if now - datetime.fromisoformat(i["created_at"]) <= ALERT_FRESH]
    if component.down and component.down >= (component.replicas or 1):
        return "down", "не работает"
    if component.down:
        return "partial", f"не работает {component.down} из {component.replicas}"
    if component.stopped and component.stopped >= (component.replicas or 1):
        return "stopped", "остановлен командой"
    if fresh:
        return "alert", "по нему только что был алерт"
    if component.kind in (DOCKER_KIND, HOST_KIND, K8S_NODE_KIND, ZABBIX_HOST_KIND) or component.metrics_jobs:
        return "ok", "работает"
    return "unknown", "состояние неизвестно"  # ни Docker, ни мониторинг о нём не знают: зелёным не красим


def _short(name: str, room: int) -> str:
    return name if len(name) <= room else name[: room - 1] + "…"


def _names(names: list[str], limit: int = 3) -> str:
    """Имена через запятую. Длинный список обрывается словами, а не многоточием."""
    if len(names) <= limit:
        return ", ".join(names)
    return ", ".join(names[:limit]) + f" и ещё {len(names) - limit}"


def view(system_map: SystemMap, items: list[dict[str, Any]], now: datetime) -> list[dict[str, Any]]:
    """Всё, что нужно шаблону карты: группы сервисов со схемой и состоянием каждого."""
    by_service = incidents_by_service(system_map, items)
    groups = []
    for namespace in system_map.namespaces:
        parts = [c for c in system_map.components if c.namespace == namespace]
        if not parts:
            continue
        names = [c.name for c in parts]
        edges = [(c.name, dep) for c in parts for dep in c.depends_on if dep in names and dep != c.name]
        plan = layout(names, edges)
        nodes = []
        for c in sorted(parts, key=lambda c: c.name):
            mine = by_service.get((c.namespace, c.name), [])
            state, state_text = _state(c, mine, now)
            kind_key, kind_name = kind_of(c.kind)
            x, y = plan["place"].get(c.name, (0, 0))
            recent = sum(1 for i in mine if now - datetime.fromisoformat(i["created_at"]) <= ALERT_RECENT)
            nodes.append(
                {
                    "name": c.name,
                    # счётчик алертов занимает правый край плашки, имени остаётся меньше места
                    "short": _short(c.name, NAME_FITS - 3 if recent else NAME_FITS),
                    "x": x,
                    "y": y,
                    "loose": c.name in plan["loose"],
                    "href": href(c.namespace, c.name),
                    "state": state,
                    "state_text": state_text,
                    "kind": kind_key,
                    "kind_name": kind_name,
                    "replicas": c.replicas,
                    "monitored": bool(c.metrics_jobs),
                    "recent": recent,
                    "needs": [d for d in c.depends_on if d in names],
                    "needed_by": sorted(a for a, b in edges if b == c.name),
                    "component": c,
                }
            )
        # Остановленный командой сервис сам по себе не беда. Но если к нему обращается кто-то работающий,
        # для того он так же недоступен, как упавший: на схеме это авария. Когда остановлены и он, и все,
        # кто к нему ходит, это выключенная целиком часть системы, и красить её красным незачем.
        working = {n["name"] for n in nodes if n["state"] not in ("stopped", "down")}
        for n in nodes:
            if n["state"] == "stopped" and working & set(n["needed_by"]):
                n["state"], n["state_text"] = "down", "остановлен, а к нему обращаются другие"
        broken = {n["name"] for n in nodes if n["state"] in ("down", "partial")}
        for n in nodes:
            # кто из тех, к кому он обращается, сейчас не работает: авария соседа придёт сюда
            n["hit_by"] = [d for d in n["needs"] if d in broken]
            if n["state"] == "down":
                n["label"] = "не работает"
            elif n["state"] == "partial":
                n["label"] = n["state_text"]
            elif n["state"] == "stopped":
                n["label"] = "остановлен"
            elif n["state"] == "alert":
                n["label"] = "только что был алерт"
            elif n["hit_by"]:
                n["label"] = "под ударом: " + _short(_names(n["hit_by"], 1), 12)
            else:
                many = n["replicas"] and n["replicas"] > 1
                n["label"] = n["kind_name"] + (f", {n['replicas']} шт." if many else "")
        for edge in plan["edges"]:
            edge["learned"] = edge["target"] in next(c for c in parts if c.name == edge["source"]).learned
            edge["broken"] = edge["target"] in broken  # авария пойдёт по этой стрелке назад, к тому, кто зависит
        title = system_map.title(namespace)  # одно место, где группы получают имена: серверы, проект, namespace
        groups.append(
            {
                "namespace": namespace,
                "title": title,
                "nodes": nodes,
                "edges": plan["edges"],
                "width": plan["width"],
                "height": plan["height"],
                "node_w": NODE_W,
                "node_h": NODE_H,
                "trouble": len(broken) + sum(1 for n in nodes if n["state"] == "alert"),
                "alerts": [a for a in system_map.alerts if a.namespace == namespace],
            }
        )
    # сначала группы, где что-то не так, потом самые большие
    return sorted(groups, key=lambda g: (-g["trouble"], -len(g["nodes"])))


def headline(groups: list[dict[str, Any]]) -> dict[str, Any]:
    """Что с системой сейчас, одной фразой и несколькими числами. Это первое, что человек читает на карте."""
    nodes = [n for g in groups for n in g["nodes"]]
    down = [n["name"] for n in nodes if n["state"] in ("down", "partial")]
    alert = [n["name"] for n in nodes if n["state"] == "alert"]
    # остановленному сервису чужая авария не мешает: под ударом только те, кто сейчас работает
    hit = [n["name"] for n in nodes if n["hit_by"] and n["state"] not in ("down", "partial", "stopped")]
    if down:
        mood = "bad"
        text = ("Не работает " if len(down) == 1 else "Не работают: ") + _names(down) + "."
        if hit:
            text += f" Под ударом {_names(hit)}: {'он обращается' if len(hit) == 1 else 'они обращаются'} к упавшим."
    elif alert:
        mood = "warn"
        text = "Только что был алерт по " + _names(alert) + ". Остальное в порядке."
    else:
        mood = "ok"
        text = "Сейчас всё спокойно: упавших сервисов нет, свежих алертов тоже."
    return {
        "mood": mood,
        "text": text,
        "total": len(nodes),
        "down": len(down),
        "alert": len(alert),
        "unwatched": sum(1 for n in nodes if not n["monitored"]),
        "links": sum(len(g["edges"]) for g in groups),
        # в подписи к цветам показываем только те виды, что есть на карте
        "kinds": [
            {"key": key, "name": name, "hint": hint, "count": sum(1 for n in nodes if n["kind"] == key)}
            for key, (name, hint) in LEGEND.items()
            if any(n["kind"] == key for n in nodes)
        ],
    }


def exporter_hint(images: list[str]) -> str:
    text = " ".join(images).lower()
    return next((tool for key, tool in EXPORTERS.items() if key in text), "")

"""Связи между сервисами, которые dozorny замечает сам: кто к кому обращается.

Источник простой и честный: ошибки подключения в логах. Если сервис пишет «failed to resolve host 'db'»,
значит, он ходит в db. Такие находки копятся от расследования к расследованию и ложатся на карту системы.
Мониторинг об этих связях обычно не знает, а для разбора они важнее всего остального.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from ..ports import Store
from .models import Alert, Evidence
from .sysmap import SEEN_IN_LOGS, Component, SystemMap

# Связь берём только из строки, где подключение не удалось: иначе в неё попадёт любой адрес из любого лога.
# Эти же слова уходят в запрос к хранилищу логов, когда карта строится при подключении.
FAILURE_WORDS = (
    "refused", "timed out", "timeout", "unreachable", "reset by peer", "no route to host",
    "could not connect", "failed to connect", "connection failed", "failed to resolve",
    "not known", "no such host", "max retries exceeded", "ECONNREFUSED", "ETIMEDOUT",
)  # fmt: skip
FAILURES = "|".join(w.lower() for w in FAILURE_WORDS)
_FAILED = re.compile(
    FAILURES + r"|broken pipe|(can|could)('t| not|not) connect|connection (error|closed)|connect error|"
    r"could not translate|ehostunreach|enotfound",
    re.IGNORECASE,
)
_NAMED = [
    re.compile(r"""failed to resolve host ['"]([^'"\s]+)['"]"""),
    re.compile(r"""could not translate host name ["']([^"'\s]+)["']"""),
    re.compile(r"""connection to server at ["']([^"'\s]+)["'](?: \([^)]*\))?, port (\d+)"""),
    re.compile(r"""host=['"]?([\w.-]+)['"]?,? port=['"]?(\d+)"""),
    re.compile(r"""lookup ([\w.-]+)(?: on \S+)?: no such host"""),
    re.compile(r"""getaddrinfo \w+ ([\w.-]+)"""),
    re.compile(r"""dial tcp ([\w.-]+):(\d+)"""),
    re.compile(r"""(?:connect(?:ion|ing)? to|unable to reach|cannot reach) ['"]?([\w.-]+)['"]?(?::(\d+))?""", re.I),
    re.compile(r"""\b[a-z][a-z0-9+]*://(?:[^@/\s]+@)?([\w.-]+)(?::(\d+))?"""),
]
# Просто «имя:порт». Ловит много лишнего (status:500, code:404), поэтому порт должен быть похож на сетевой.
_HOST_PORT = re.compile(r"(?<![\w.:/-])([A-Za-z][\w.-]*|\d{1,3}(?:\.\d{1,3}){3}):(\d{2,5})(?![\w.])")
_IP = re.compile(r"\d{1,3}(?:\.\d{1,3}){3}")
_WELL_KNOWN = {22, 25, 53, 80, 110, 143, 389, 443, 465, 587, 636, 993}
_NOT_HOSTS = {
    "localhost", "127.0.0.1", "0.0.0.0", "::1", "status", "code", "error", "errno", "line", "port", "pid",
    "server", "host", "the", "a", "database", "upstream", "backend", "remote", "peer", "tcp", "udp",
}  # fmt: skip
_SOURCE_LABELS = ("service", "app", "job", "deployment", "statefulset", "daemonset", "host")


def source_of(alert: Alert) -> str:
    """Чьи логи собраны по этому алерту: имя сервиса из его меток."""
    return next((alert.labels[k] for k in _SOURCE_LABELS if alert.labels.get(k)), "")


def extract(text: str) -> dict[str, tuple[str, str]]:
    """К кому не удалось подключиться, судя по тексту логов. Адрес -> (порт, строка, где он найден)."""
    found: dict[str, tuple[str, str]] = {}

    def note(host: str, port: str | None, line: str) -> None:
        host = host.strip(".").lower()
        if not host or host in _NOT_HOSTS or len(host) > 120 or host in found:
            return
        found[host] = (port or "", line.strip()[:240])

    for line in text.splitlines():
        if not _FAILED.search(line):
            continue
        for pattern in _NAMED:
            for match in pattern.finditer(line):
                note(match.group(1), match.group(2) if pattern.groups > 1 else None, line)
        for match in _HOST_PORT.finditer(line):
            port = int(match.group(2))
            if port >= 1024 or port in _WELL_KNOWN:
                note(match.group(1), match.group(2), line)
    return found


def learn(store: Store, alert: Alert, evidence: Iterable[Evidence], now: Any) -> int:
    """Запоминает связи, найденные в логах одного расследования. Возвращает, сколько нашлось."""
    source = source_of(alert)
    if not source:
        return 0
    count = 0
    for ev in evidence:
        if not ev.ok or "lines" not in ev.stats:
            continue  # это не логи
        for target, (port, line) in extract(ev.text).items():
            if target == source.lower():
                continue
            store.note_link(source, target, port, line, now)
            count += 1
    return count


def apply(system_map: SystemMap, links: Iterable[dict[str, Any]]) -> SystemMap:
    """Кладёт замеченные связи на карту. Кого на карте нет, добавляет отдельной строкой: мониторинг его не видит."""
    for link in links:
        target = str(link["target"])
        for owner in [c for c in system_map.components if c.name == link["source"]]:
            short = target.split(".")[0]  # db.prod.svc.cluster.local это тот же db
            known = next(
                (c for c in system_map.components if c.namespace == owner.namespace and c.name in (target, short)),
                None,
            )
            if known is None and _IP.fullmatch(target):
                # Голый адрес сервисом не считаем: чей он, неизвестно, а у контейнеров он ещё и меняется.
                # Показываем как есть, вместе с портом, отдельной строки на карте ему не заводим.
                name = f"{target}:{link['port']}" if link.get("port") else target
            else:
                if known is None:
                    known = Component(owner.namespace, target, SEEN_IN_LOGS)
                    system_map.components.append(known)
                name = known.name
            if name not in owner.depends_on:
                owner.depends_on.append(name)
                owner.learned[name] = str(link.get("example", ""))
    return system_map


def current_map(store: Store) -> SystemMap | None:
    """Последняя карта системы вместе со связями, замеченными в логах."""
    raw = store.latest_map()
    return apply(SystemMap.from_json(raw), store.links()) if raw else None

"""Метрики из Prometheus и совместимых с ним систем (VictoriaMetrics, Thanos, Mimir)."""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

from ...core.models import Alert, Evidence
from ...core.sysmap import HOST_KIND, HOSTS, NO_NAMESPACE, AlertRule, Component, SystemMap
from ...reduce.series import summarize

# Метрики, в которых уже записано, кто кого вызывает: их пишут Tempo и сервисные сетки.
# Имя метрики, метка вызывающего и метка вызываемого.
SERVICE_GRAPHS = (
    ("traces_service_graph_request_total", "client", "server"),
    ("istio_requests_total", "source_workload", "destination_workload"),
)
JOB_KIND = "job в Prometheus"
RULES_TTL_S = 300  # правила алертов меняются редко, а спрашивать их на каждый алерт незачем
COMPARATORS = (">=", "<=", "==", "!=", ">", "<")


class Query(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    expr: str


class PrometheusConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["prometheus"]
    url: str
    queries: list[Query] = []
    # Сам подбирает запросы под алерт: берёт выражение из его правила и известные метрики сервиса.
    # Не задано: включается, когда своих запросов нет.
    auto: bool | None = None
    step_s: int = Field(default=15, gt=0)
    timeout_s: float = Field(default=15, gt=0)
    max_series: int = Field(default=5, gt=0)


def _moved(share: float, floor: float = 0.0) -> Callable[[list[float]], bool]:
    """Величина заметно менялась: разброс больше доли от максимума, а сам максимум выше порога."""

    def check(values: list[float]) -> bool:
        top = max(values)
        return top > floor and (top - min(values)) > share * abs(top)

    return check


# Метрики, которые есть почти у всех. Запрос выполняется, только если у алерта есть нужные метки,
# а пустой ответ молча пропускается: у сервиса этой метрики может и не быть.
# Третьим идёт условие, при котором ряд стоит показывать. Модель маленькая, и ровная память
# или сервис, который всё окно отвечал, это для неё не сведения, а шум.
CATALOGUE: list[tuple[str, str, Callable[[list[float]], bool]]] = [
    ("Сервис отвечает Prometheus (1 да, 0 нет)", 'up{job="$job"}', lambda values: min(values) < 1),
    ("Память процесса, байты", 'process_resident_memory_bytes{job="$job"}', _moved(0.3)),
    ("Процессор, занято ядер", 'rate(process_cpu_seconds_total{job="$job"}[1m])', _moved(0.5, floor=0.5)),
    (
        "Перезапуски контейнеров за 10 минут",
        'increase(kube_pod_container_status_restarts_total{namespace="$namespace",pod="$pod"}[10m])',
        lambda values: max(values) > 0,
    ),
    (
        "Память контейнера, байты",
        'container_memory_working_set_bytes{namespace="$namespace",pod="$pod",container!=""}',
        _moved(0.3),
    ),
]


# Метрики сервера от node_exporter. Сервер ищется по имени или адресу из алерта: у сервиса и у сборщика
# метрик на одной машине порты разные, а имя машины одно, поэтому порт в отборе не учитывается.
# Показывается только то, что вышло за разумные пределы: полный диск, кончившаяся память, перегруз.
_ON_HOST = 'instance=~"$__host(:[0-9]+)?"'
_DISKS = _ON_HOST + ',fstype!~"tmpfs|overlay|squashfs|ramfs|devtmpfs|nsfs"'
HOST_CATALOGUE: list[tuple[str, str, Callable[[list[float]], bool]]] = [
    (
        "Диск сервера занят, доля от 0 до 1",
        f"max by (mountpoint) (1 - node_filesystem_avail_bytes{{{_DISKS}}} / node_filesystem_size_bytes{{{_DISKS}}})",
        lambda values: max(values) > 0.85,
    ),
    (
        "Свободная память сервера, доля от 0 до 1",
        f"node_memory_MemAvailable_bytes{{{_ON_HOST}}} / node_memory_MemTotal_bytes{{{_ON_HOST}}}",
        lambda values: min(values) < 0.1,
    ),
    (
        "Нагрузка сервера на одно ядро (load5 делить на число ядер)",
        f'node_load5{{{_ON_HOST}}} / count without (cpu, mode) (node_cpu_seconds_total{{{_ON_HOST},mode="idle"}})',
        lambda values: max(values) > 1.5,
    ),
    (
        "Процессы, убитые сервером за нехватку памяти, за 10 минут",
        f"increase(node_vmstat_oom_kill{{{_ON_HOST}}}[10m])",
        lambda values: max(values) > 0,
    ),
    (
        "Процессор сервера ждёт диск, доля времени от 0 до 1",
        f'avg without (cpu, mode) (rate(node_cpu_seconds_total{{{_ON_HOST},mode="iowait"}}[1m]))',
        lambda values: max(values) > 0.2,
    ),
]


def host_of(alert: Alert) -> str:
    """Имя или адрес машины, о которой алерт. Пусто, если по меткам его не понять."""
    for key in ("node", "nodename", "host", "hostname"):
        if alert.labels.get(key):
            return alert.labels[key]
    return alert.labels.get("instance", "").rsplit(":", 1)[0]


@dataclass(frozen=True)
class _Ask:
    name: str
    expr: str  # готовое выражение, метки уже подставлены
    quiet: bool = False  # пустой ответ или ошибку не показывать: запрос подобран автоматически
    mine: bool = False  # оставить только ряды, которые относятся к этому алерту
    worth: Callable[[list[float]], bool] | None = None  # показывать ряд, только если он говорит о чём-то


def _top_level(expr: str, tokens: tuple[str, ...]) -> list[tuple[int, str]]:
    """Где в выражении стоят эти знаки вне скобок и кавычек."""
    found, depth, quote, i = [], 0, "", 0
    while i < len(expr):
        ch = expr[i]
        if quote:
            if ch == "\\":
                i += 1
            elif ch == quote:
                quote = ""
        elif ch in "\"'`":
            quote = ch
        elif ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        elif depth == 0:
            token = next((t for t in tokens if expr.startswith(t, i)), None)
            if token:
                found.append((i, token))
                i += len(token) - 1
        i += 1
    return found


def split_threshold(expr: str) -> tuple[str, str]:
    """Делит правило алерта на то, что измеряется, и порог: 'a / b > 0.2' даёт ('a / b', '> 0.2').

    Само правило отвечает только там, где условие выполнено. Чтобы увидеть, как величина шла к порогу,
    её надо спросить без сравнения.
    """
    expr = " ".join(expr.split())
    hits = _top_level(expr, COMPARATORS)
    if not hits:
        return expr, ""
    pos, op = hits[-1]
    right = expr[pos + len(op) :].strip()
    if right.startswith("bool "):
        right = right[5:].strip()
    try:
        float(right)
    except ValueError:
        return expr, ""  # справа не число, а другое выражение: делить нечего
    return expr[:pos].strip(), f"{op} {right}"


def split_ratio(expr: str) -> list[str]:
    """Числитель и знаменатель, если выражение это одно деление. Обе части полезно видеть отдельно."""
    hits = _top_level(expr, ("/",))
    if len(hits) != 1:
        return []
    left, right = expr[: hits[0][0]].strip(), expr[hits[0][0] + 1 :].strip()
    if not left or not right or right.split("(")[0].strip() in ("on", "ignoring", "group_left", "group_right"):
        return []
    for part in (left, right):
        try:
            float(part)
            return []  # деление на число: это не доля, а пересчёт единиц
        except ValueError:
            pass
    return [left, right]


def _short(expr: str, limit: int = 90) -> str:
    return expr if len(expr) <= limit else expr[: limit - 1] + "…"


class PrometheusCollector:
    name = "prometheus"
    config_model = PrometheusConfig

    def __init__(self, cfg: PrometheusConfig, transport: httpx.AsyncBaseTransport | None = None):
        self.cfg = cfg
        self.url = cfg.url.rstrip("/")
        self.auto = cfg.auto if cfg.auto is not None else not cfg.queries
        self._transport = transport  # подменяется в тестах
        self._rules: tuple[float, dict[str, list[dict[str, Any]]]] = (0.0, {})

    async def _rule_for(self, client: httpx.AsyncClient, alert: Alert) -> dict[str, Any] | None:
        """Правило, по которому сработал алерт. Берётся у самого Prometheus."""
        expires, rules = self._rules
        if expires < time.monotonic():
            r = await client.get(f"{self.url}/api/v1/rules", params={"type": "alert"})
            r.raise_for_status()
            rules = {}
            for group in r.json()["data"]["groups"]:
                for rule in group.get("rules") or []:
                    rules.setdefault(str(rule.get("name")), []).append(rule)
            self._rules = (time.monotonic() + RULES_TTL_S, rules)
        candidates = rules.get(alert.name) or []
        # правил с одним именем бывает несколько, наше то, чьи постоянные метки есть у алерта
        for rule in candidates:
            if all(alert.labels.get(k) == v for k, v in (rule.get("labels") or {}).items()):
                return rule
        return candidates[0] if candidates else None

    async def _asks(self, client: httpx.AsyncClient, alert: Alert) -> list[_Ask]:
        asks = [_Ask(q.name, alert.render(q.expr)) for q in self.cfg.queries if not alert.missing_labels(q.expr)]
        if not self.auto:
            return asks
        try:
            rule = await self._rule_for(client, alert)
        except (httpx.HTTPError, KeyError, ValueError):
            rule = None  # правил не узнали: остаются известные метрики
        if rule and rule.get("query"):
            value, condition = split_threshold(str(rule["query"]))
            name = "Величина из правила алерта" + (f" (алерт срабатывает при {condition})" if condition else "")
            asks.append(_Ask(name, value, quiet=True, mine=True))
            asks += [_Ask(f"Часть правила: {_short(part)}", part, quiet=True, mine=True) for part in split_ratio(value)]
        known = {a.expr for a in asks}
        for name, template, worth in CATALOGUE:
            expr = alert.render(template)
            if not alert.missing_labels(template) and expr not in known:
                asks.append(_Ask(name, expr, quiet=True, worth=worth))
        host = host_of(alert)
        if host and re.fullmatch(r"[\w.-]+", host):
            pattern = re.escape(host).replace("\\-", "-")
            for name, template, worth in HOST_CATALOGUE:
                asks.append(_Ask(name, template.replace("$__host", pattern), quiet=True, worth=worth))
        return asks

    async def collect(self, alert: Alert, start: datetime, end: datetime) -> list[Evidence]:
        lines: list[str] = []
        async with httpx.AsyncClient(timeout=self.cfg.timeout_s, transport=self._transport) as client:
            # Запрос выполняется, только если у алерта есть все метки, которые в нём упомянуты.
            asks = await self._asks(client, alert)
            if not asks:
                return []
            for ask in asks:
                r = await client.get(
                    f"{self.url}/api/v1/query_range",
                    params={
                        "query": ask.expr,
                        "start": start.timestamp(),
                        "end": end.timestamp(),
                        "step": self.cfg.step_s,
                    },
                )
                if ask.quiet and r.status_code >= 400:
                    continue
                r.raise_for_status()
                result = r.json()["data"]["result"]
                if ask.mine:
                    own = [
                        s
                        for s in result
                        if all(alert.labels.get(k) == v for k, v in s["metric"].items() if k in alert.labels)
                    ]
                    result = own or result
                if not result and not ask.quiet:
                    lines.append(f"{ask.name}: нет данных")
                for series in result[: self.cfg.max_series]:
                    labels = ",".join(f"{k}={v}" for k, v in series["metric"].items() if k != "__name__")
                    points = [(float(t), float(v)) for t, v in series["values"]]
                    if ask.worth is not None and points and not ask.worth([v for _, v in points]):
                        continue
                    suffix = f" ({labels})" if labels else ""
                    lines.append(f"{ask.name}{suffix}: {summarize(points, start.timestamp())}")
        if not lines:
            return []
        return [Evidence(self.name, "Метрики за окно (время в UTC)", "\n".join(lines), {"series": len(lines)})]

    async def discover(self, system_map: SystemMap) -> None:
        """Отмечает на карте, кого опрашивает мониторинг, и какие алерты настроены."""
        async with httpx.AsyncClient(timeout=self.cfg.timeout_s, transport=self._transport) as client:
            targets = (await client.get(f"{self.url}/api/v1/targets", params={"state": "active"})).json()
            rules = (await client.get(f"{self.url}/api/v1/rules", params={"type": "alert"})).json()
            calls = await self._calls(client)
            seen = await self._containers(client) if system_map.auto else []
            hosts = await self._hosts(client) if system_map.auto else []
        active = targets["data"]["activeTargets"]
        groups = rules["data"]["groups"]
        if system_map.auto:
            self._map_from_targets(system_map, active, groups)
            for host in hosts:
                if system_map.component(HOSTS, host.name) is None:
                    system_map.components.append(host)
                    if HOSTS not in system_map.namespaces:
                        system_map.namespaces.append(HOSTS)
            for namespace, name, kind, count in seen:
                # сервис, который мониторинг сам не опрашивает, но о котором знают метрики кластера или машины
                if system_map.component(namespace, name) is None and system_map.named(name) is None:
                    system_map.components.append(Component(namespace, name, kind, replicas=count))
                    if namespace not in system_map.namespaces:
                        system_map.namespaces.append(namespace)
        for caller, callee in calls:
            for component in system_map.components:
                if component.name == caller and callee != caller and callee not in component.depends_on:
                    component.depends_on.append(callee)
        if system_map.auto:
            return
        for target in active:
            labels = target.get("labels") or {}
            ns, job = labels.get("namespace"), labels.get("job")
            if ns not in system_map.namespaces or not job:
                continue
            pod = labels.get("pod", "")
            for component in system_map.components:
                if component.namespace != ns:
                    continue
                mine = labels.get("service") == component.name or pod.startswith(component.name + "-")
                if mine and job not in component.metrics_jobs:
                    component.metrics_jobs.append(job)
        for group in groups:
            for rule in group.get("rules") or []:
                ns = (rule.get("labels") or {}).get("namespace")
                if ns is None:
                    ns = next((n for n in system_map.namespaces if f'namespace="{n}"' in rule.get("query", "")), None)
                if ns in system_map.namespaces:
                    summary = (rule.get("annotations") or {}).get("summary", "")
                    system_map.alerts.append(AlertRule(str(rule.get("name")), str(ns), str(summary)))

    async def _calls(self, client: httpx.AsyncClient) -> list[tuple[str, str]]:
        """Кто кого вызывал за последний час, по метрикам трассировки. Пусто, если таких метрик нет."""
        calls: list[tuple[str, str]] = []
        for metric, caller, callee in SERVICE_GRAPHS:
            try:
                r = await client.get(
                    f"{self.url}/api/v1/query",
                    params={"query": f"sum by ({caller}, {callee}) (increase({metric}[1h])) > 0"},
                )
                r.raise_for_status()
                for series in r.json()["data"]["result"]:
                    pair = (series["metric"].get(caller), series["metric"].get(callee))
                    if pair[0] and pair[1]:
                        calls.append((str(pair[0]), str(pair[1])))
            except (httpx.HTTPError, KeyError, ValueError):
                continue  # метрики нет или запрос не прошёл: связи из неё просто не будет
        return calls

    async def _hosts(self, client: httpx.AsyncClient) -> list[Component]:
        """Серверы, на которых стоит node_exporter: имя, ядра, память, самый занятый диск."""

        async def ask(query: str) -> list[dict[str, Any]]:
            try:
                r = await client.get(f"{self.url}/api/v1/query", params={"query": query})
                r.raise_for_status()
                return list(r.json()["data"]["result"])
            except (httpx.HTTPError, KeyError, ValueError):
                return []

        def by_instance(series: list[dict[str, Any]]) -> dict[str, float]:
            found = {}
            for one in series:
                try:
                    found[str(one["metric"]["instance"])] = float(one["value"][1])
                except (KeyError, IndexError, TypeError, ValueError):
                    continue  # ответ не того вида: без этой цифры карта обойдётся
            return found

        names = await ask("node_uname_info")
        if not names:
            return []
        cores = by_instance(await ask('count by (instance) (node_cpu_seconds_total{mode="idle"})'))
        memory = by_instance(await ask("node_memory_MemTotal_bytes"))
        skip = 'fstype!~"tmpfs|overlay|squashfs|ramfs|devtmpfs|nsfs"'
        disk = by_instance(
            await ask(
                f"max by (instance) (1 - node_filesystem_avail_bytes{{{skip}}} / node_filesystem_size_bytes{{{skip}}})"
            )
        )
        up = by_instance(await ask('up{job=~".*node.*"}'))
        hosts = []
        for series in names:
            instance = str(series["metric"].get("instance", ""))
            name = str(series["metric"].get("nodename") or instance.rsplit(":", 1)[0])
            if not name or "nodename" not in series["metric"]:
                continue  # это не ответ node_exporter
            facts = []
            if instance in cores:
                facts.append(f"ядер {cores[instance]:.0f}")
            if instance in memory:
                facts.append(f"память {memory[instance] / 2**30:.0f} ГиБ")
            if instance in disk:
                facts.append(f"самый занятый диск заполнен на {disk[instance] * 100:.0f}%")
            host = Component(HOSTS, name, HOST_KIND, facts=facts, metrics_jobs=[str(series["metric"].get("job", ""))])
            host.down = int(up.get(instance, 1) == 0)
            hosts.append(host)
        return hosts

    async def _containers(self, client: httpx.AsyncClient) -> list[tuple[str, str, str, int]]:
        """Сервисы из метрик кластера (kube-state-metrics) и машины (cAdvisor): где, имя, вид, сколько."""
        asks = [
            ("kube_deployment_spec_replicas", "Deployment, по метрикам"),
            ("kube_statefulset_replicas", "StatefulSet, по метрикам"),
            ('count by (name) (container_last_seen{name!="", pod=""})', "контейнер, по метрикам cAdvisor"),
        ]
        found: list[tuple[str, str, str, int]] = []
        for query, kind in asks:
            try:
                r = await client.get(f"{self.url}/api/v1/query", params={"query": query})
                r.raise_for_status()
                for series in r.json()["data"]["result"]:
                    metric = series["metric"]
                    name = metric.get("deployment") or metric.get("statefulset") or metric.get("name")
                    if name:
                        found.append(
                            (
                                str(metric.get("namespace", NO_NAMESPACE)),
                                str(name),
                                kind,
                                int(float(series["value"][1])),
                            )
                        )
            except (httpx.HTTPError, KeyError, ValueError, IndexError):
                continue  # таких метрик нет: это нормально
        return found

    @staticmethod
    def _map_from_targets(system_map: SystemMap, active: list[dict[str, Any]], groups: list[dict[str, Any]]) -> None:
        """Карта без Kubernetes: сервисом считается каждый job, который опрашивает Prometheus."""
        where: dict[str, str] = {}  # job -> его namespace
        for target in active:
            labels = target.get("labels") or {}
            job = labels.get("job")
            if not job:
                continue
            ns = str(labels.get("namespace") or NO_NAMESPACE)
            # Сервис уже нашли Kubernetes или Docker: не заводим второй такой же, а отмечаем, что мониторинг его видит.
            same = system_map.named(str(job)) if "namespace" not in labels else system_map.component(ns, str(job))
            if same is not None and same.kind != JOB_KIND:
                where.setdefault(str(job), same.namespace)
                if str(job) not in same.metrics_jobs:
                    same.metrics_jobs.append(str(job))
                continue
            where.setdefault(str(job), ns)
            component = system_map.component(ns, str(job))
            if component is None:
                component = Component(ns, str(job), JOB_KIND, replicas=0, metrics_jobs=[str(job)])
                system_map.components.append(component)
                if ns not in system_map.namespaces:
                    system_map.namespaces.append(ns)
            component.replicas = (component.replicas or 0) + 1
            if target.get("health") != "up":
                component.down += 1
        for group in groups:
            for rule in group.get("rules") or []:
                query = str(rule.get("query", ""))
                home = (rule.get("labels") or {}).get("namespace")
                if home is None:
                    # правило без метки namespace относим к сервису, чей job упомянут в его выражении
                    owner = next((j for j in where if f'job="{j}"' in query), None)
                    home = where.get(owner, NO_NAMESPACE) if owner else NO_NAMESPACE
                if home not in system_map.namespaces:
                    system_map.namespaces.append(str(home))
                summary = (rule.get("annotations") or {}).get("summary", "")
                system_map.alerts.append(AlertRule(str(rule.get("name")), str(home), str(summary)))

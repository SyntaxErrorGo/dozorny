"""Метрики из Prometheus и совместимых с ним систем (VictoriaMetrics, Thanos, Mimir)."""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

from ...core.models import Alert, Evidence
from ...core.sysmap import NO_NAMESPACE, AlertRule, Component, SystemMap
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


# Метрики, которые есть почти у всех. Запрос выполняется, только если у алерта есть нужные метки,
# а пустой ответ молча пропускается: у сервиса этой метрики может и не быть.
CATALOGUE = [
    Query(name="Сервис отвечает Prometheus (1 да, 0 нет)", expr='up{job="$job"}'),
    Query(name="Память процесса, байты", expr='process_resident_memory_bytes{job="$job"}'),
    Query(name="Процессор, занято ядер", expr='rate(process_cpu_seconds_total{job="$job"}[1m])'),
    Query(
        name="Перезапуски контейнеров за 10 минут",
        expr='increase(kube_pod_container_status_restarts_total{namespace="$namespace",pod="$pod"}[10m])',
    ),
    Query(
        name="Память контейнера, байты",
        expr='container_memory_working_set_bytes{namespace="$namespace",pod="$pod",container!=""}',
    ),
]


@dataclass(frozen=True)
class _Ask:
    name: str
    expr: str  # готовое выражение, метки уже подставлены
    quiet: bool = False  # пустой ответ или ошибку не показывать: запрос подобран автоматически
    mine: bool = False  # оставить только ряды, которые относятся к этому алерту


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
        for q in CATALOGUE:
            expr = alert.render(q.expr)
            if not alert.missing_labels(q.expr) and expr not in known:
                asks.append(_Ask(q.name, expr, quiet=True))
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
        active = targets["data"]["activeTargets"]
        groups = rules["data"]["groups"]
        if system_map.auto:
            self._map_from_targets(system_map, active, groups)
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

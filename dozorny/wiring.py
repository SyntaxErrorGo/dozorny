"""Сборка приложения из конфига. Единственное место, которое знает и про ядро, и про адаптеры."""

from __future__ import annotations

import logging
import os
import secrets
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

from pydantic import ValidationError

from . import config as config_module
from .adapters.collect import REGISTRY
from .adapters.collect.docker import DockerAlerts
from .adapters.intake.alertmanager import AlertmanagerIntake
from .adapters.intake.prometheus_poll import PrometheusAlerts
from .adapters.intake.zabbix import ZabbixIntake
from .adapters.llm.openai_compat import OpenAICompatReasoner
from .adapters.notify.chat import ChatWebhookNotifier, WebhookNotifier
from .adapters.notify.email import EmailNotifier
from .adapters.notify.file import FileNotifier
from .adapters.notify.telegram import TelegramNotifier
from .adapters.store.sqlite import SQLiteStore
from .config import Config, ConfigError, explain
from .core import changes, models
from .core.discovery import discover
from .core.oncall import Policy
from .core.sysmap import SystemMap
from .core.worker import Worker
from .ports import AlertFeed, Collector, Discoverer, Intake, Notifier

log = logging.getLogger("dozorny")


@dataclass
class Deps:
    intakes: dict[str, Intake]
    worker: Worker
    token: str  # пустая строка значит, что секрет не требуется
    discoverers: list[Discoverer] = field(default_factory=list)
    namespaces: list[str] = field(default_factory=list)
    auto_map: bool = False  # карта без списка namespace: по тому, что знает мониторинг
    feeds: list[tuple[AlertFeed, float]] = field(default_factory=list)  # откуда сами забираем алерты и как часто
    config_notifiers: list[Notifier] = field(default_factory=list)  # каналы из конфига, без добавленных в интерфейсе
    oncall: Policy = field(default_factory=Policy)  # когда и сколько раз напоминать о невзятом расследовании
    config_oncall: Policy = field(default_factory=Policy)  # то же, как задано конфигом
    origin: str = "file"  # откуда настройки: file, env, setup или empty
    llm_base_url: str = ""
    # Перезапускает опрос алертов и осмотр после смены источников. Ставит приложение при старте.
    reload: Callable[[], Awaitable[None]] | None = None

    async def refresh_map(self) -> SystemMap | None:
        """Осматривает систему и сохраняет карту. None, если осмотр не настроен."""
        if not self.discoverers or not (self.namespaces or self.auto_map):
            return None
        now = datetime.now(UTC)
        system_map = await discover(self.discoverers, self.namespaces, now, auto=self.auto_map)
        store = self.worker.store
        previous = store.latest_map()
        if system_map.notes and previous is not None:
            # Какой-то источник не ответил, снимок неполный. Сохранять его нельзя: в журнал изменений
            # попало бы, что половина системы пропала, а через минуту появилась снова.
            log.warning("осмотр неполный, карта не обновлена: %s", "; ".join(system_map.notes))
            return system_map
        found = changes.record(store, previous, system_map)
        if found:
            log.info("в системе замечено изменений: %s", found)
        known = {(row["source"], row["target"]) for row in store.links()}
        for source, target, port, example in system_map.found_links:
            if (source, target) not in known and source != target:
                store.note_link(source, target, port, example, now)
                known.add((source, target))
        self.worker.store.save_map(system_map.to_json(), now)
        return system_map


def build_collectors(cfg: Config) -> list[Collector]:
    collectors: list[Collector] = []
    for i, raw in enumerate(cfg.sources):
        kind = raw.get("type")
        if kind not in REGISTRY:
            raise ConfigError(f"sources.{i}.type: неизвестный источник {kind!r}, доступны: {sorted(REGISTRY)}")
        cls = REGISTRY[kind]
        try:
            collectors.append(cls(cls.config_model.model_validate(raw)))
        except ValidationError as exc:
            raise ConfigError("ошибки в конфиге:\n" + explain(exc, prefix=f"sources.{i}.")) from None
    return collectors


def build_notifiers(cfg: Config) -> list[Notifier]:
    notifiers: list[Notifier] = []
    if cfg.notify.reports_dir:
        notifiers.append(FileNotifier(cfg.notify.reports_dir))
    token = os.environ.get(cfg.notify.telegram.token_env, "")
    chat_id = os.environ.get(cfg.notify.telegram.chat_id_env, "")
    if token and chat_id:
        escalation = os.environ.get(cfg.notify.telegram.escalation_chat_id_env, "")
        notifiers.append(TelegramNotifier(token, chat_id, escalation_chat_id=escalation))
    if not notifiers:
        raise ConfigError("notify: отчёт некуда отправлять, задай reports_dir или переменные Telegram")
    return notifiers


def build_integrations(saved: dict[str, str]) -> list[Notifier]:
    """Каналы, заданные в интерфейсе. Неполная настройка пропускается: её ещё заполняют."""
    found: list[Notifier] = []
    if saved.get("telegram_token") and saved.get("telegram_chat_id"):
        escalation = saved.get("telegram_escalation_chat_id", "")
        found.append(
            TelegramNotifier(saved["telegram_token"], saved["telegram_chat_id"], escalation_chat_id=escalation)
        )
    if saved.get("slack_url"):
        found.append(ChatWebhookNotifier("slack", saved["slack_url"]))
    if saved.get("mattermost_url"):
        found.append(ChatWebhookNotifier("mattermost", saved["mattermost_url"]))
    if saved.get("webhook_url"):
        found.append(WebhookNotifier(saved["webhook_url"]))
    if saved.get("smtp_host") and saved.get("email_to"):
        to = [a.strip() for a in saved["email_to"].replace(";", ",").split(",") if a.strip()]
        port = int(saved["smtp_port"]) if saved.get("smtp_port", "").isdigit() else 587
        found.append(
            EmailNotifier(
                saved["smtp_host"],
                port,
                saved.get("email_from") or saved.get("smtp_user") or "dozorny@localhost",
                to,
                saved.get("smtp_user", ""),
                saved.get("smtp_password", ""),
                saved.get("smtp_tls") or "starttls",
            )
        )
    return found


async def telegram_chats(token: str) -> list[tuple[str, str]]:
    """В каких чатах есть бот с этим токеном: номер и название. Для страницы интеграций."""
    return await TelegramNotifier(token, "").chats()


def apply_integrations(deps: Deps) -> None:
    """Подключает каналы из интерфейса к работающему сервису: то, что задано конфигом, плюс то, что ввели руками."""
    from_config = [n.name for n in deps.config_notifiers]
    extra = [n for n in build_integrations(config_module.saved_integrations()) if n.name not in from_config]
    deps.worker.notifiers = [*deps.config_notifiers, *extra]
    # Срок до напоминания со страницы интеграций действует, только когда сам Telegram подключён там же:
    # иначе решает конфиг.
    minutes = config_module.saved_integrations().get("telegram_remind_min", "")
    if "telegram" not in from_config and minutes.isdigit():
        deps.oncall = replace(deps.config_oncall, remind_after=timedelta(minutes=int(minutes)))
    else:
        deps.oncall = deps.config_oncall


def build_playbooks(cfg: Config) -> list[models.Playbook]:
    return [
        models.Playbook(
            name=p.name,
            match=dict(p.match),
            context=p.context,
            checks=tuple(models.Check(c.title, c.command) for c in p.checks),
        )
        for p in cfg.playbooks
    ]


def _own_token(cfg: Config) -> str:
    """Секрет, который dozorny придумал сам. Лежит рядом с базой, чтобы пережить перезапуск."""
    path = Path(cfg.storage.path).parent / "token"
    if path.exists():
        return path.read_text(encoding="utf-8").strip()
    token = secrets.token_urlsafe(24)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(token + "\n", encoding="utf-8")
    path.chmod(0o600)
    return token


def resolve_token(cfg: Config, *, create: bool = True) -> str:
    token = os.environ.get(cfg.intake.token_env, "")
    if not token and cfg.intake.generate_token and not cfg.intake.allow_anonymous:
        if not create:
            return "будет создан при первом запуске"
        token = _own_token(cfg)
        log.warning(
            "секрет для входа в интерфейс: %s (лежит в %s, свой задаётся переменной %s)",
            token,
            Path(cfg.storage.path).parent / "token",
            cfg.intake.token_env,
        )
    if not token and not cfg.intake.allow_anonymous:
        raise ConfigError(
            f"intake: не задан секрет вебхука. Положи его в переменную {cfg.intake.token_env} "
            "или, если сервис в закрытой сети, поставь intake.allow_anonymous: true"
        )
    return token


def build_reasoner(cfg: Config) -> OpenAICompatReasoner:
    return OpenAICompatReasoner(
        cfg.llm.base_url,
        cfg.llm.model,
        os.environ.get(cfg.llm.api_key_env, ""),
        cfg.llm.timeout_s,
        cfg.llm.structured,
    )


def _discoverers(collectors: list[Collector]) -> list[Discoverer]:
    # Осматривать систему умеют источники, у которых есть метод discover. Сначала те, кто знает сервисы
    # наверняка (Kubernetes, Docker), потом мониторинг, в конце логи: каждый дополняет то, что нашли до него.
    order = ["kubernetes", "docker", "prometheus"]
    able = sorted(
        (c for c in collectors if hasattr(c, "discover")),
        key=lambda c: order.index(c.name) if c.name in order else len(order),
    )
    return able  # type: ignore[return-value]


def build_feeds(cfg: Config) -> list[tuple[AlertFeed, float]]:
    feeds: list[tuple[AlertFeed, float]] = []
    for p in cfg.intake.poll:
        if p.type == "docker":
            feeds.append((DockerAlerts(p.url, p.project, p.timeout_s), p.interval_s))
        else:
            feeds.append((PrometheusAlerts(p.url, p.timeout_s), p.interval_s))
    return feeds


def reconfigure(deps: Deps, cfg: Config) -> None:
    """Меняет источники, модель и опрос алертов у работающего сервиса: адреса ввели на экране подключения.

    Очередь, база и история остаются теми же. Сначала собирается всё новое, и только потом подменяется старое:
    если в адресах ошибка, сервис продолжит работать как работал.
    """
    collectors = build_collectors(cfg)
    reasoner = build_reasoner(cfg)
    feeds = build_feeds(cfg)
    deps.worker.collectors = collectors
    deps.worker.reasoner = reasoner
    deps.discoverers = _discoverers(collectors)
    deps.namespaces = list(cfg.discovery.namespaces)
    deps.auto_map = cfg.discovery.auto
    deps.feeds = feeds
    deps.origin = cfg.origin
    deps.llm_base_url = cfg.llm.base_url


def _oncall(cfg: Config) -> Policy:
    rule = cfg.notify.oncall
    return Policy(remind_after=timedelta(minutes=rule.remind_after_min), max_reminders=rule.max_reminders)


def build(cfg: Config, *, open_store: bool = True) -> Deps:
    """open_store=False нужен для check-config: проверить конфиг, не создавая файл базы."""
    token = resolve_token(cfg, create=open_store)
    collectors = build_collectors(cfg)
    notifiers = build_notifiers(cfg)
    playbooks = build_playbooks(cfg)
    reasoner = build_reasoner(cfg)
    worker = Worker(
        store=SQLiteStore(cfg.storage.path if open_store else ":memory:"),
        collectors=collectors,
        reasoner=reasoner,
        notifiers=notifiers,
        playbooks=playbooks,
        before=timedelta(minutes=cfg.window.before_min),
        after=timedelta(minutes=cfg.window.after_min),
        cooldown=timedelta(minutes=cfg.cooldown_min),
        retention=timedelta(days=cfg.storage.retention_days),
        group_wait=timedelta(seconds=cfg.grouping.wait_s),
        group_by=cfg.grouping.by,
        group_join=timedelta(seconds=cfg.grouping.join_s),
    )
    deps = Deps(
        intakes={"alertmanager": AlertmanagerIntake(), "zabbix": ZabbixIntake()},
        worker=worker,
        token=token,
        discoverers=_discoverers(collectors),
        namespaces=list(cfg.discovery.namespaces),
        auto_map=cfg.discovery.auto,
        feeds=build_feeds(cfg),
        origin=cfg.origin,
        llm_base_url=cfg.llm.base_url,
        config_notifiers=list(notifiers),
        oncall=_oncall(cfg),
        config_oncall=_oncall(cfg),
    )
    if open_store:
        apply_integrations(deps)
    return deps

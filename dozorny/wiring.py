"""Сборка приложения из конфига. Единственное место, которое знает и про ядро, и про адаптеры."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from pydantic import ValidationError

from .adapters.collect import REGISTRY
from .adapters.intake.alertmanager import AlertmanagerIntake
from .adapters.intake.zabbix import ZabbixIntake
from .adapters.llm.openai_compat import OpenAICompatReasoner
from .adapters.notify.file import FileNotifier
from .adapters.notify.telegram import TelegramNotifier
from .adapters.store.sqlite import SQLiteStore
from .config import Config, ConfigError, explain
from .core import models
from .core.discovery import discover
from .core.sysmap import SystemMap
from .core.worker import Worker
from .ports import Collector, Discoverer, Intake, Notifier


@dataclass
class Deps:
    intakes: dict[str, Intake]
    worker: Worker
    token: str  # пустая строка значит, что секрет не требуется
    discoverers: list[Discoverer] = field(default_factory=list)
    namespaces: list[str] = field(default_factory=list)

    async def refresh_map(self) -> SystemMap | None:
        """Осматривает систему и сохраняет карту. None, если осмотр не настроен."""
        if not self.namespaces or not self.discoverers:
            return None
        now = datetime.now(UTC)
        system_map = await discover(self.discoverers, self.namespaces, now)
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
        notifiers.append(TelegramNotifier(token, chat_id))
    if not notifiers:
        raise ConfigError("notify: отчёт некуда отправлять, задай reports_dir или переменные Telegram")
    return notifiers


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


def resolve_token(cfg: Config) -> str:
    token = os.environ.get(cfg.intake.token_env, "")
    if not token and not cfg.intake.allow_anonymous:
        raise ConfigError(
            f"intake: не задан секрет вебхука. Положи его в переменную {cfg.intake.token_env} "
            "или, если сервис в закрытой сети, поставь intake.allow_anonymous: true"
        )
    return token


def build(cfg: Config, *, open_store: bool = True) -> Deps:
    """open_store=False нужен для check-config: проверить конфиг, не создавая файл базы."""
    token = resolve_token(cfg)
    collectors = build_collectors(cfg)
    notifiers = build_notifiers(cfg)
    playbooks = build_playbooks(cfg)
    reasoner = OpenAICompatReasoner(
        cfg.llm.base_url,
        cfg.llm.model,
        os.environ.get(cfg.llm.api_key_env, ""),
        cfg.llm.timeout_s,
        cfg.llm.structured,
    )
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
    # Осматривать систему умеют источники, у которых есть метод discover. Kubernetes идёт первым:
    # он создаёт на карте сервисы, остальные их дополняют.
    discoverers = sorted((c for c in collectors if hasattr(c, "discover")), key=lambda c: c.name != "kubernetes")
    return Deps(
        intakes={"alertmanager": AlertmanagerIntake(), "zabbix": ZabbixIntake()},
        worker=worker,
        token=token,
        discoverers=discoverers,  # type: ignore[arg-type]
        namespaces=list(cfg.discovery.namespaces),
    )

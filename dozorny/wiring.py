"""Сборка приложения из конфига. Единственное место, которое знает и про ядро, и про адаптеры."""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import timedelta

from pydantic import ValidationError

from .adapters.collect import REGISTRY
from .adapters.intake.alertmanager import AlertmanagerIntake
from .adapters.llm.openai_compat import OpenAICompatReasoner
from .adapters.notify.file import FileNotifier
from .adapters.notify.telegram import TelegramNotifier
from .config import Config, ConfigError, explain
from .ports import Collector, Intake, Notifier, Reasoner


@dataclass
class Deps:
    intakes: dict[str, Intake]
    collectors: list[Collector]
    reasoner: Reasoner
    notifiers: list[Notifier]
    before: timedelta
    after: timedelta
    cooldown_min: float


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


def build(cfg: Config) -> Deps:
    return Deps(
        intakes={"alertmanager": AlertmanagerIntake()},
        collectors=build_collectors(cfg),
        reasoner=OpenAICompatReasoner(
            cfg.llm.base_url, cfg.llm.model, os.environ.get(cfg.llm.api_key_env, ""), cfg.llm.timeout_s
        ),
        notifiers=build_notifiers(cfg),
        before=timedelta(minutes=cfg.window.before_min),
        after=timedelta(minutes=cfg.window.after_min),
        cooldown_min=cfg.cooldown_min,
    )

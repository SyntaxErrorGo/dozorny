"""Конфиг: один YAML, проверяется по схеме при старте. Секреты только через переменные окружения."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError


class ConfigError(Exception):
    """Ошибка в конфиге с понятным человеку текстом."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")  # опечатка в имени поля это ошибка, а не тихий пропуск


class LLM(_Strict):
    base_url: str
    model: str
    api_key_env: str = "LLM_API_KEY"
    timeout_s: float = Field(default=600, gt=0)
    # как просить у сервера строгий JSON: по схеме, просто JSON или никак
    structured: Literal["json_schema", "json_object", "none"] = "json_schema"


class Window(_Strict):
    before_min: float = Field(default=15, gt=0)
    after_min: float = Field(default=2, ge=0)


class Telegram(_Strict):
    token_env: str = "TELEGRAM_TOKEN"
    chat_id_env: str = "TELEGRAM_CHAT_ID"


class Notify(_Strict):
    reports_dir: str | None = "reports"
    telegram: Telegram = Telegram()


class Intake(_Strict):
    token_env: str = "DOZORNY_TOKEN"
    # вебхук и API без секрета. Только для закрытой сети, где чужой запрос исключён.
    allow_anonymous: bool = False


class Storage(_Strict):
    path: str = "data/dozorny.db"
    retention_days: float = Field(default=90, gt=0)


class Check(_Strict):
    title: str
    command: str


class Playbook(_Strict):
    name: str
    match: dict[str, str] = {}
    context: str = ""
    checks: list[Check] = []


class Grouping(_Strict):
    # Сколько секунд алерт ждёт соседей, прежде чем начнётся разбор. Ноль выключает склейку.
    wait_s: float = Field(default=15, ge=0, le=600)
    # Алерты с одинаковым значением первой найденной метки из этого списка считаются одной поломкой.
    by: list[str] = ["namespace", "service", "job", "host", "instance"]
    # Сосед, опоздавший к началу разбора не больше чем на столько секунд, присоединяется к нему:
    # вместо второго отчёта приходит короткое сообщение. Ноль: каждый опоздавший разбирается заново.
    join_s: float = Field(default=120, ge=0, le=3600)


class Discovery(_Strict):
    # Какие namespace агент осматривает сам, чтобы построить карту системы. Пусто: осмотра нет.
    namespaces: list[str] = []


class Config(_Strict):
    version: Literal[1] = 1
    llm: LLM
    intake: Intake = Intake()
    storage: Storage = Storage()
    window: Window = Window()
    cooldown_min: float = Field(default=10, ge=0)
    sources: list[dict[str, Any]] = Field(min_length=1)
    playbooks: list[Playbook] = []
    discovery: Discovery = Discovery()
    grouping: Grouping = Grouping()
    notify: Notify = Notify()


def explain(exc: ValidationError, prefix: str = "") -> str:
    lines = []
    for err in exc.errors():
        where = ".".join(str(p) for p in err["loc"])
        lines.append(f"  {prefix}{where}: {err['msg']}")
    return "\n".join(lines)


# Модель меняют чаще всего остального: локальная на стенде, по ключу для удобной работы, своя в бою.
# Чтобы ради этого не держать вторую копию конфига, адрес и имя модели можно задать снаружи.
LLM_ENV = {"base_url": "DOZORNY_LLM_BASE_URL", "model": "DOZORNY_LLM_MODEL"}


def _override_llm(data: dict[str, Any]) -> None:
    llm = data.get("llm")
    if not isinstance(llm, dict):
        return  # на кривой раздел пожалуется проверка ниже, своим понятным текстом
    for field, env in LLM_ENV.items():
        value = os.environ.get(env, "").strip()
        if value:
            llm[field] = value


def load(path: str | None = None) -> Config:
    path = path or os.environ.get("DOZORNY_CONFIG", "config.yaml")
    try:
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    except FileNotFoundError:
        raise ConfigError(f"файл конфига не найден: {path}") from None
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path}: это не YAML: {exc}") from None
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: на верхнем уровне должен быть словарь")
    _override_llm(data)
    try:
        return Config.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(f"{path}: ошибки в конфиге:\n{explain(exc)}") from None

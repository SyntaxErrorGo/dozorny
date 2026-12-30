"""Конфиг: один YAML, проверяется по схеме при старте. Секреты только через переменные окружения."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator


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
    # Чат старших: туда уходит второе и следующие напоминания, если расследование никто не взял. Можно не задавать.
    escalation_chat_id_env: str = "TELEGRAM_ESCALATION_CHAT_ID"


class Oncall(_Strict):
    """Что делать, пока расследование никто не взял. Работает в каналах, где есть кнопка «Взял»: сейчас это Telegram."""

    remind_after_min: float = Field(default=10, ge=0)  # ноль: не напоминать
    max_reminders: int = Field(default=3, ge=0, le=20)


class Notify(_Strict):
    reports_dir: str | None = "reports"
    telegram: Telegram = Telegram()
    oncall: Oncall = Oncall()


class Poll(_Strict):
    """Откуда dozorny сам забирает горящие алерты, чтобы не настраивать вебхук в Alertmanager."""

    # prometheus: алерты, которые уже горят в Prometheus. docker: dozorny сам замечает упавшие контейнеры.
    type: Literal["prometheus", "docker"]
    url: str
    project: str | None = None  # для docker: следить только за контейнерами этого проекта
    interval_s: float = Field(default=30, ge=5, le=600)
    timeout_s: float = Field(default=10, gt=0)


class Intake(_Strict):
    token_env: str = "DOZORNY_TOKEN"
    # вебхук и API без секрета. Только для закрытой сети, где чужой запрос исключён.
    allow_anonymous: bool = False
    # Секрет не задан: придумать его при первом запуске, сохранить рядом с базой и написать в журнал.
    generate_token: bool = False
    poll: list[Poll] = []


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
    # Без списка namespace: сервисами считается всё, что опрашивает Prometheus. Подходит и без Kubernetes.
    auto: bool = False


class Config(_Strict):
    version: Literal[1] = 1
    llm: LLM
    intake: Intake = Intake()
    storage: Storage = Storage()
    window: Window = Window()
    cooldown_min: float = Field(default=10, ge=0)
    sources: list[dict[str, Any]] = []
    playbooks: list[Playbook] = []
    discovery: Discovery = Discovery()
    grouping: Grouping = Grouping()
    notify: Notify = Notify()
    # Откуда взялись настройки: файл, переменные окружения, экран подключения или пока ниоткуда.
    origin: Literal["file", "env", "setup", "empty"] = "file"

    @model_validator(mode="after")
    def _needs_sources(self) -> Config:
        if not self.sources and self.origin != "empty":
            raise ValueError("sources: нужен хотя бы один источник")
        return self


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


# Запуск без файла конфига: хватает адреса Prometheus, остальное dozorny подбирает сам.
ENV_PROMETHEUS, ENV_LOKI, ENV_OPENSEARCH = "DOZORNY_PROMETHEUS_URL", "DOZORNY_LOKI_URL", "DOZORNY_OPENSEARCH_URL"
ENV_DOCKER = "DOZORNY_DOCKER_URL"
# По этому файлу видно, что dozorny запущен внутри кластера Kubernetes: тогда кластер подключается сам.
IN_CLUSTER = Path("/var/run/secrets/kubernetes.io/serviceaccount/token")


# Адреса, которые человек ввёл на экране подключения. Лежат рядом с базой и переживают перезапуск.
SETUP_PATH = Path("data") / "setup.json"
SETUP_FIELDS = ("prometheus", "loki", "opensearch", "docker", "llm_base_url", "llm_model")
DEFAULT_LLM = {"base_url": "http://localhost:11434/v1", "model": "qwen2.5:3b"}


# Куда слать разбор, если это задано в интерфейсе: чаты, почта, вебхук. Лежит рядом с базой отдельным файлом,
# потому что здесь секреты: токен бота, адреса вебхуков, пароль почты. Файл закрыт для всех, кроме владельца.
INTEGRATIONS_PATH = Path("data") / "integrations.json"
INTEGRATION_FIELDS = {
    "telegram": ("telegram_token", "telegram_chat_id", "telegram_escalation_chat_id", "telegram_remind_min"),
    "slack": ("slack_url",),
    "mattermost": ("mattermost_url",),
    "webhook": ("webhook_url",),
    "email": ("email_to", "email_from", "smtp_host", "smtp_port", "smtp_user", "smtp_password", "smtp_tls"),
}
# Что из этого секрет: на страницу обратно не выводится никогда.
INTEGRATION_SECRETS = {"telegram_token", "slack_url", "mattermost_url", "webhook_url", "smtp_password"}


def saved_integrations() -> dict[str, str]:
    try:
        data = json.loads(INTEGRATIONS_PATH.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}
    known = {f for fields in INTEGRATION_FIELDS.values() for f in fields}
    return {k: str(v) for k, v in data.items() if k in known and v} if isinstance(data, dict) else {}


def save_integrations(values: dict[str, str]) -> None:
    INTEGRATIONS_PATH.parent.mkdir(parents=True, exist_ok=True)
    INTEGRATIONS_PATH.touch(mode=0o600, exist_ok=True)
    INTEGRATIONS_PATH.chmod(0o600)  # до записи: секрет не должен ни мгновения лежать открытым
    data = {k: v.strip() for k, v in values.items() if v and v.strip()}
    INTEGRATIONS_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def from_addresses(given: dict[str, str]) -> dict[str, Any]:
    """Конфиг из одних адресов: остальное dozorny подбирает сам. Без адреса Prometheus источников нет."""
    prometheus = given.get("prometheus", "").strip().rstrip("/")
    loki = given.get("loki", "").strip().rstrip("/")
    opensearch = given.get("opensearch", "").strip().rstrip("/")
    docker = given.get("docker", "").strip().rstrip("/")
    sources: list[dict[str, Any]] = []
    intake: dict[str, Any] = {"generate_token": True}
    if prometheus:
        sources.append({"type": "prometheus", "url": prometheus})
        intake["poll"] = [{"type": "prometheus", "url": prometheus}]
    if loki:
        sources.append({"type": "loki", "url": loki})
    if opensearch:
        sources.append(
            {
                "type": "opensearch",
                "url": opensearch,
                "index": "*,-.*",  # все индексы, кроме служебных
                "message_field": ["message", "msg", "log"],
                "filter": "auto",
            }
        )
    if docker:
        # В начало: маленькая модель сильнее всего смотрит на первые строки данных, а «контейнер остановлен»
        # обычно и есть ответ. Когда с контейнерами всё в порядке, этот источник не добавляет ни строки.
        sources.insert(0, {"type": "docker", "url": docker})
        intake.setdefault("poll", []).append({"type": "docker", "url": docker})
    if sources and IN_CLUSTER.is_file():
        sources.append({"type": "kubernetes"})  # адрес и учётку он берёт из пода, в котором запущен
    llm = {
        "base_url": given.get("llm_base_url", "").strip().rstrip("/") or DEFAULT_LLM["base_url"],
        "model": given.get("llm_model", "").strip() or DEFAULT_LLM["model"],
    }
    return {"llm": llm, "sources": sources, "intake": intake, "discovery": {"auto": bool(prometheus)}}


def from_env() -> dict[str, Any] | None:
    """Конфиг из переменных окружения. None, если адрес Prometheus не задан."""
    given = {
        "prometheus": os.environ.get(ENV_PROMETHEUS, ""),
        "loki": os.environ.get(ENV_LOKI, ""),
        "opensearch": os.environ.get(ENV_OPENSEARCH, ""),
        "docker": os.environ.get(ENV_DOCKER, ""),
    }
    return from_addresses(given) if given["prometheus"].strip() else None


def saved_setup() -> dict[str, str]:
    try:
        data = json.loads(SETUP_PATH.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}
    return {k: str(data.get(k, "")) for k in SETUP_FIELDS} if isinstance(data, dict) else {}


def save_setup(given: dict[str, str]) -> None:
    SETUP_PATH.parent.mkdir(parents=True, exist_ok=True)
    data = {k: given.get(k, "").strip() for k in SETUP_FIELDS}
    SETUP_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    SETUP_PATH.chmod(0o600)


def load(path: str | None = None) -> Config:
    explicit = path or os.environ.get("DOZORNY_CONFIG")
    path = explicit or "config.yaml"
    try:
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    except FileNotFoundError:
        if explicit:
            raise ConfigError(f"файл конфига не найден: {path}") from None
        # Файла нет, и его никто не называл: берём адреса из переменных, потом те, что введены на экране подключения.
        # Если нет и их, сервис всё равно запускается и ждёт, пока адрес введут в интерфейсе.
        data, origin = from_env(), "env"
        if data is None:
            given = saved_setup()
            data, origin = from_addresses(given), "setup" if given.get("prometheus") else "empty"
        data["origin"] = origin
        path = {"env": "переменные окружения", "setup": str(SETUP_PATH), "empty": "без конфига"}[origin]
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path}: это не YAML: {exc}") from None
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: на верхнем уровне должен быть словарь")
    _override_llm(data)
    try:
        return Config.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(f"{path}: ошибки в конфиге:\n{explain(exc)}") from None

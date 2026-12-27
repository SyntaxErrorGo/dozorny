from pathlib import Path

import pytest

from dozorny import config, wiring
from dozorny.cli import main

GOOD = """
llm: {base_url: "http://localhost:11434/v1", model: m}
storage: {path: "%s"}
sources:
  - type: prometheus
    url: http://localhost:9090
    queries: [{name: q, expr: up}]
playbooks:
  - name: shop
    match: {job: shop}
    context: Сервис в docker compose
    checks: [{title: Жива ли база, command: docker compose ps db}]
  - name: default
notify: {reports_dir: reports}
"""


@pytest.fixture(autouse=True)
def token(monkeypatch):
    monkeypatch.setenv("DOZORNY_TOKEN", "s3cret")


def write(tmp_path: Path, text: str) -> str:
    path = tmp_path / "config.yaml"
    path.write_text(text.replace("%s", str(tmp_path / "data" / "dozorny.db")), encoding="utf-8")
    return str(path)


def test_good_config_builds_everything(tmp_path):
    deps = wiring.build(config.load(write(tmp_path, GOOD)))
    w = deps.worker
    assert [c.name for c in w.collectors] == ["prometheus"]
    assert [n.name for n in w.notifiers] == ["file"]
    assert [p.name for p in w.playbooks] == ["shop", "default"]
    assert w.playbooks[0].checks[0].command == "docker compose ps db"
    assert deps.token == "s3cret" and (tmp_path / "data" / "dozorny.db").exists()


@pytest.mark.parametrize("name", ["config.example.yaml", "deploy/config.example.yaml", "stand/config.yaml"])
def test_every_config_shipped_in_the_repo_is_valid(name, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    deps = wiring.build(config.load(str(Path(__file__).parent.parent / name)), open_store=False)
    assert deps.worker.playbooks, "пример без плейбука даёт отчёт без раздела «Что проверить»"


def test_model_address_and_name_can_be_set_from_the_environment(tmp_path, monkeypatch):
    path = write(tmp_path, GOOD)
    monkeypatch.setenv("DOZORNY_LLM_BASE_URL", "https://api.example.com/v1")
    monkeypatch.setenv("DOZORNY_LLM_MODEL", "big-one")
    cfg = config.load(path)
    assert (cfg.llm.base_url, cfg.llm.model) == ("https://api.example.com/v1", "big-one")

    # пустая переменная это «не задано»: в docker compose она приходит пустой строкой, а не отсутствует
    monkeypatch.setenv("DOZORNY_LLM_BASE_URL", "")
    monkeypatch.setenv("DOZORNY_LLM_MODEL", "  ")
    cfg = config.load(path)
    assert (cfg.llm.base_url, cfg.llm.model) == ("http://localhost:11434/v1", "m")


def test_version_flag(capsys):
    with pytest.raises(SystemExit) as stop:
        main(["--version"])
    assert stop.value.code == 0 and capsys.readouterr().out.startswith("dozorny 0.")


def test_missing_secret_is_an_error_unless_anonymous_is_allowed(tmp_path, monkeypatch):
    monkeypatch.delenv("DOZORNY_TOKEN")
    with pytest.raises(config.ConfigError) as err:
        wiring.build(config.load(write(tmp_path, GOOD)))
    assert "DOZORNY_TOKEN" in str(err.value) and "allow_anonymous" in str(err.value)
    deps = wiring.build(config.load(write(tmp_path, GOOD + "intake: {allow_anonymous: true}\n")))
    assert deps.token == ""


def test_grouping_is_on_by_default_and_can_be_switched_off(tmp_path):
    from datetime import timedelta

    text = GOOD % (tmp_path / "d.db")
    worker = wiring.build(config.load(write(tmp_path, text)), open_store=False).worker
    assert worker.group_wait == timedelta(seconds=15) and worker.group_by[:2] == ("namespace", "service")
    assert worker.group_join == timedelta(seconds=120)
    off = wiring.build(config.load(write(tmp_path, text + "grouping: {wait_s: 0}\n")), open_store=False).worker
    assert off.group_wait == timedelta(0)
    with pytest.raises(config.ConfigError, match=r"grouping\.wait:"):
        config.load(write(tmp_path, text + "grouping: {wait: 5}\n"))


def test_typo_in_field_name_is_reported_with_its_path(tmp_path):
    with pytest.raises(config.ConfigError) as err:
        config.load(write(tmp_path, GOOD.replace("llm: {base_url", "llm: {base_ulr")))
    assert "llm.base_url" in str(err.value) and "llm.base_ulr" in str(err.value)


def test_bad_source_is_reported_with_its_index(tmp_path):
    cfg = config.load(write(tmp_path, GOOD.replace("queries: [{name: q, expr: up}]", "queries: [{name: q}]")))
    with pytest.raises(config.ConfigError) as err:
        wiring.build(cfg)
    assert "sources.0.queries.0.expr" in str(err.value)
    # без своих запросов источник не ошибка: он подбирает их сам
    auto = wiring.build(config.load(write(tmp_path, GOOD.replace("queries: [{name: q, expr: up}]", "queries: []"))))
    assert auto.worker.collectors[0].auto


def test_unknown_source_type_lists_the_known_ones(tmp_path):
    cfg = config.load(write(tmp_path, GOOD.replace("type: prometheus", "type: nagios")))
    with pytest.raises(config.ConfigError) as err:
        wiring.build(cfg)
    assert "nagios" in str(err.value) and "prometheus" in str(err.value)


def test_check_config_validates_without_creating_the_database(tmp_path, capsys):
    assert main(["-c", write(tmp_path, GOOD), "check-config"]) == 0
    out = capsys.readouterr().out
    assert "Конфиг в порядке" in out and "секрет вебхука: задан" in out
    assert not (tmp_path / "data").exists()
    assert main(["-c", str(tmp_path / "missing.yaml"), "check-config"]) == 2
    assert "не найден" in capsys.readouterr().err


def test_discover_command_says_what_is_missing_when_not_configured(tmp_path, capsys):
    assert main(["-c", write(tmp_path, GOOD), "discover"]) == 2
    assert "discovery.namespaces" in capsys.readouterr().err

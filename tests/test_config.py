from pathlib import Path

import pytest

from dozorny import config, wiring
from dozorny.cli import main

GOOD = """
llm: {base_url: "http://localhost:11434/v1", model: m}
sources:
  - type: prometheus
    url: http://localhost:9090
    queries: [{name: q, expr: up}]
notify: {reports_dir: reports}
"""


def write(tmp_path: Path, text: str) -> str:
    path = tmp_path / "config.yaml"
    path.write_text(text, encoding="utf-8")
    return str(path)


def test_good_config_builds_everything(tmp_path):
    deps = wiring.build(config.load(write(tmp_path, GOOD)))
    assert [c.name for c in deps.collectors] == ["prometheus"]
    assert [n.name for n in deps.notifiers] == ["file"]


def test_example_config_from_the_repo_is_valid():
    example = Path(__file__).parent.parent / "config.example.yaml"
    wiring.build(config.load(str(example)))


def test_typo_in_field_name_is_reported_with_its_path(tmp_path):
    with pytest.raises(config.ConfigError) as err:
        config.load(write(tmp_path, GOOD.replace("llm: {base_url", "llm: {base_ulr")))
    assert "llm.base_url" in str(err.value) and "llm.base_ulr" in str(err.value)


def test_bad_source_is_reported_with_its_index(tmp_path):
    cfg = config.load(write(tmp_path, GOOD.replace("queries: [{name: q, expr: up}]", "queries: []")))
    with pytest.raises(config.ConfigError) as err:
        wiring.build(cfg)
    assert "sources.0.queries" in str(err.value)


def test_unknown_source_type_lists_the_known_ones(tmp_path):
    cfg = config.load(write(tmp_path, GOOD.replace("type: prometheus", "type: nagios")))
    with pytest.raises(config.ConfigError) as err:
        wiring.build(cfg)
    assert "nagios" in str(err.value) and "prometheus" in str(err.value)


def test_check_config_exit_codes(tmp_path, capsys):
    assert main(["-c", write(tmp_path, GOOD), "check-config"]) == 0
    assert "Конфиг в порядке" in capsys.readouterr().out
    assert main(["-c", str(tmp_path / "missing.yaml"), "check-config"]) == 2
    assert "не найден" in capsys.readouterr().err

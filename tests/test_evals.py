import asyncio
import json
from pathlib import Path

import pytest
from conftest import GOOD_ANSWER, PLAYBOOK, FakeCollector, FakeReasoner, make_alert

from dozorny import config, evals
from dozorny.core.pipeline import investigate
from dozorny.core.prompt import data_block
from dozorny.wiring import build_playbooks

ROOT = Path(__file__).parent.parent
SCENARIOS = evals.load_scenarios(ROOT / "evals" / "scenarios")
RECORDED = [s for s in SCENARIOS if s.case is not None]
EXPECT = evals.Expect(
    cause_all=(("баз", "db"), ("подключ",)),
    evidence_any=("connection to db refused",),
    checks_any=("Лог базы",),
)


def outcome(answer=None):
    from datetime import timedelta

    reasoner = FakeReasoner(None if answer is None else json.dumps(answer, ensure_ascii=False))
    window = {"before": timedelta(minutes=10), "after": timedelta(minutes=2)}
    return asyncio.run(
        investigate(make_alert(), collectors=[FakeCollector()], reasoner=reasoner, playbooks=(PLAYBOOK,), **window)
    )


def test_right_cause_with_a_verified_quote_and_the_right_check_is_correct():
    g = evals.grade(outcome(), PLAYBOOK, EXPECT)
    assert g.correct and g.checks_ok is True
    assert (g.quotes_verified, g.quotes_total) == (1, 2)


def test_right_words_without_the_proving_quote_are_not_correct():
    answer = {**GOOD_ANSWER, "evidence": [{"claim": "x", "quote": "order 123 failed"}]}
    g = evals.grade(outcome(answer), PLAYBOOK, EXPECT)
    assert g.cause_ok and not g.evidence_ok and not g.correct


def test_vague_cause_is_not_correct_even_with_the_right_quote():
    g = evals.grade(
        outcome({**GOOD_ANSWER, "cause": "Проблемы в работе сервиса или его зависимостей."}), PLAYBOOK, EXPECT
    )
    assert g.evidence_ok and not g.cause_ok and not g.correct


def test_blaming_the_wrong_thing_is_not_correct_even_with_the_right_words():
    strict = evals.Expect(cause_all=(("сервис",), ("подключ",)), cause_none=("баз",), evidence_any=EXPECT.evidence_any)
    assert not evals.grade(outcome(), PLAYBOOK, strict).correct  # «сервис не может подключиться к базе»
    fine = {**GOOD_ANSWER, "cause": "Сервис не может подключиться, потому что сам не запущен."}
    assert evals.grade(outcome(fine), PLAYBOOK, strict).correct


def test_wrong_check_and_unparsed_answer():
    g = evals.grade(outcome({**GOOD_ANSWER, "checks": [1]}), PLAYBOOK, EXPECT)
    assert g.correct and g.checks_ok is False
    broken = outcome()
    broken.diagnosis, broken.result = None, "unparsed"
    g = evals.grade(broken, PLAYBOOK, EXPECT)
    assert not g.correct and g.result == "unparsed"


def test_case_survives_export_and_import():
    out = outcome()
    text = evals.case_to_json(make_alert(), out.evidence, out.window_start, out.window_end)
    case = evals.case_from_json(text)
    assert case.alert.labels["job"] == "shop" and case.evidence[0].text == out.evidence[0].text
    assert case.start == out.window_start


def test_eval_run_and_table():
    out = outcome()
    case = evals.Case(make_alert(), out.evidence, out.window_start, out.window_end)
    scenarios = [
        evals.Scenario("db", "База упала", "", "ShopHighErrorRate", EXPECT, case),
        evals.Scenario("later", "Ещё не записан", "", "X", EXPECT, None),
    ]
    lines: list[str] = []
    results = asyncio.run(evals.run(scenarios, FakeReasoner(), (PLAYBOOK,), 2, lines.append))
    assert [g.correct for g in results["db"]] == [True, True] and "later" not in results
    assert any("не записан" in line for line in lines)
    text = evals.table(scenarios, results, "fake-model")
    assert "| База упала | 2 из 2 | 2 из 2 | 2 из 4 |" in text and "Итого верных разборов: 2 из 2 (100%)" in text


# --- записанные сценарии: проверки, которым модель не нужна ---


def test_every_scenario_has_expectations_and_scripts():
    assert len(SCENARIOS) >= 8
    for s in SCENARIOS:
        folder = ROOT / "evals" / "scenarios" / s.name
        assert s.expect.cause_all and s.expect.evidence_any, s.name
        assert (folder / "break.sh").is_file() and (folder / "fix.sh").is_file(), s.name


def test_expected_checks_exist_in_the_stand_playbook(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    titles = {c.title for p in build_playbooks(config.load(str(ROOT / "stand" / "config.yaml"))) for c in p.checks}
    for s in SCENARIOS:
        assert set(s.expect.checks_any) <= titles, f"{s.name}: в плейбуке стенда нет таких проверок"


@pytest.mark.parametrize("scenario", RECORDED, ids=lambda s: s.name)
def test_recorded_data_contains_the_line_that_explains_the_failure(scenario):
    """Если нужной строки нет в выжимке, модель не виновата: чинить надо сбор или сжатие."""
    data = evals._norm(data_block(scenario.case.alert, scenario.case.evidence))
    assert scenario.case.alert.name == scenario.alert_name
    assert any(evals._norm(s) in data for s in scenario.expect.evidence_any)


@pytest.mark.parametrize("scenario", RECORDED, ids=lambda s: s.name)
def test_recorded_data_has_no_secrets(scenario):
    from dozorny.redact import redact

    text = data_block(scenario.case.alert, scenario.case.evidence)
    assert redact(text).masked == 0


def test_scenario_recorded_without_a_config_is_measured_without_a_playbook():
    bare = {s.name: s.bare for s in SCENARIOS}
    assert bare["docker-shop-down"] and bare["loki-db-down"] and not bare["db-down"]
    scenario = next(s for s in RECORDED if s.name == "docker-shop-down")
    reasoner = FakeReasoner()
    asyncio.run(evals.run([scenario], reasoner, [PLAYBOOK], 1))
    # плейбук стенда описывает базу данных: в запрос к модели он попасть не должен
    assert "Postgres" not in reasoner.prompts[0].text and "Проверки, которые дежурный" not in reasoner.prompts[0].text
    usual = next(s for s in RECORDED if s.name == "db-down")
    asyncio.run(evals.run([usual], reasoner, [PLAYBOOK], 1))
    assert "Postgres" in reasoner.prompts[1].text

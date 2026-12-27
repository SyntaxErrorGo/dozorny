import json

from conftest import GOOD_ANSWER

from dozorny.core.diagnosis import parse, verify

DATA = """=== Логи ===
x814  19:15:30..19:25:29  [ОШИБКА; НОВОЕ]
    order 607385 failed: OperationalError: failed to resolve host 'db': [Errno -2] Name or service not known
Доля ошибок 5xx: в начале 0, минимум 0, максимум 0.8364 в 19:25:30, сейчас 0.8364"""


def test_exact_quote_is_verified():
    assert verify("failed to resolve host 'db'", DATA) == (True, "")


def test_case_spaces_and_quotes_do_not_matter():
    ok, _ = verify("  «OperationalError:   FAILED to resolve host  'db'»  ", DATA)
    assert ok


def test_slightly_reworded_quote_is_accepted_as_close():
    ok, note = verify("order 607385 failed OperationalError failed to resolve host db", DATA)
    assert ok and note == "близко к тексту"


def test_invented_quote_is_rejected():
    ok, note = verify("FATAL: password authentication failed for user shop", DATA)
    assert not ok and "нет в собранных данных" in note


# Две соседние строки из настоящего разбора на стенде и цитата, которую модель склеила из них:
# слова и начало от второй строки, хвост с цифрами от первой.
ZABBIX = "\n".join(
    [
        "База db отвечает по сети (1 да, 0 нет) [net.tcp.service[tcp,db,5432]]: в начале 1, минимум 0, "
        "максимум 1 в 11:16:25, сейчас 0; самое резкое изменение: с 1 до 0 в 11:19:05",
        "Время установки соединения с базой db, секунды [net.tcp.service.perf[tcp,db,5432]]: в начале 0.0003827, "
        "минимум 0, максимум 0.001506 в 11:16:39, сейчас 0; самое резкое изменение: с 0.001506 до 0.0003736 в 11:16:49",
    ]
)


def test_quote_spliced_from_two_lines_is_rejected_because_its_numbers_are_from_another_line():
    spliced = (
        "Время установки соединения с базой db, секунды [net.tcp.service.perf[tcp,db,5432]]: в начале 0.0003827, "
        "минимум 0, максимум 0.001506 в 11:16:39, сейчас 0; самое резкое изменение: с 1 до 0 в 11:19:05"
    )
    assert verify(spliced, ZABBIX) == (False, "слова как в данных, а цифры другие")


def test_shortened_quote_with_the_right_numbers_is_still_close():
    ok, note = verify("Время установки соединения с базой db секунды: максимум 0.001506 в 11:16:39, сейчас 0", ZABBIX)
    assert ok and note == "близко к тексту"
    # число обрезано: 0.0015 в данных нет, есть 0.001506
    assert not verify("Время установки соединения с базой db секунды: максимум 0.0015 в 11:16:39, сейчас 0", ZABBIX)[0]


def test_too_short_quote_proves_nothing():
    ok, note = verify("0.8364", DATA)
    assert not ok and "короткая" in note


def answer(**changes):
    return json.dumps({**GOOD_ANSWER, **changes}, ensure_ascii=False)


def test_parse_marks_each_claim_and_filters_check_numbers():
    data = "order 123 failed: OperationalError: connection to db refused"
    d = parse(answer(), data, n_checks=2)
    assert [c.verified for c in d.evidence] == [True, False]
    assert d.checks == (2,)  # 7 вне плейбука, повтор убран
    assert d.confidence == "high"


def test_parse_accepts_json_wrapped_in_text_and_fences():
    d = parse("Вот ответ:\n```json\n" + answer() + "\n```", "connection to db refused", n_checks=0)
    assert d is not None and d.checks == ()


def test_no_verified_quote_forces_low_confidence():
    d = parse(answer(), "совсем другие данные", n_checks=2)
    assert d.confidence == "low" and "не подтвердилась" in d.confidence_reason


def test_garbage_is_not_a_diagnosis():
    assert parse("Причина, скорее всего, в базе данных.", DATA, 0) is None
    assert parse('{"cause": ""}', DATA, 0) is None
    assert parse('{"evidence": []', DATA, 0) is None


def test_wrong_types_inside_json_do_not_crash():
    d = parse('{"cause": "x", "evidence": "нет", "checks": ["1", true, 1.5], "confidence": 5}', DATA, 3)
    assert d is not None and d.evidence == () and d.checks == () and d.confidence == "low"

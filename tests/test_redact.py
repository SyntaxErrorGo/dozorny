from dozorny.redact import join, redact


def test_masks_secrets_and_keeps_the_rest():
    text = (
        "connect postgres://shop:hunter2@db:5432/shop failed; password=qwerty123 "
        "Authorization: Bearer abcdef1234567890 user ivan@example.ru phone +7 (999) 123-45-67 status=503"
    )
    out = redact(text)
    for secret in ("hunter2", "qwerty123", "abcdef1234567890", "ivan@example.ru", "123-45-67"):
        assert secret not in out.text
    assert "status=503" in out.text and "db:5432" in out.text
    assert out.masked >= 5


def test_clean_text_is_untouched():
    out = redact("order 42 created in 17 ms")
    assert out.text == "order 42 created in 17 ms" and out.masked == 0


def test_card_numbers_are_masked_but_long_fractions_are_not():
    out = redact("оплата картой 4111 1111 1111 1111 и 5469-3800-1234-5678, а также 4111111111111111")
    assert out.text.count("<CARD>") == 3 and "4111" not in out.text
    # Zabbix присылает значения метрик с шестнадцатью знаками после точки
    metric = redact("значение 3.500418027971862, порог 0.2")
    assert metric.text == "значение 3.500418027971862, порог 0.2" and metric.masked == 0


def test_second_pass_changes_nothing_and_counts_nothing():
    once = redact("password=qwerty123 token: abc")
    twice = redact(once.text)
    assert twice.text == once.text and twice.masked == 0


def test_join_keeps_counts_and_does_not_mask_again():
    a, b = redact("password=one"), redact("plain text")
    both = join(a, b)
    assert both.text == a.text + "\n\n" + b.text and both.masked == 1

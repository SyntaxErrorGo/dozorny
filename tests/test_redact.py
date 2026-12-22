from dozorny.redact import redact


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

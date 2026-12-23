-- Проверки, попавшие в отчёт: название и готовая команда. Раньше они были только в тексте отчёта.

ALTER TABLE reports ADD COLUMN checks_json TEXT;

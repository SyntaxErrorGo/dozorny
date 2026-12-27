-- Что ушло в модель и что она ответила, как есть (после маскирования).
-- Без этого по готовому отчёту не понять, почему вывод получился таким.

ALTER TABLE reports ADD COLUMN prompt TEXT;
ALTER TABLE reports ADD COLUMN answer TEXT;

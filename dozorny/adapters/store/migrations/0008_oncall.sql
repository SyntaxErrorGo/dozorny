-- Дежурство: кто взял расследование и когда о нём напоминали.
-- paged_at стоит только у тех расследований, чей отчёт ушёл дежурным с кнопкой «Взял»: напоминают только о них.
-- resolved_at: алерт погас сам. Напоминать о таком незачем, даже если его никто не взял.

ALTER TABLE investigations ADD COLUMN paged_at TEXT;
ALTER TABLE investigations ADD COLUMN ack_by TEXT;
ALTER TABLE investigations ADD COLUMN ack_at TEXT;
ALTER TABLE investigations ADD COLUMN ack_via TEXT;
ALTER TABLE investigations ADD COLUMN reminders INTEGER NOT NULL DEFAULT 0;
ALTER TABLE investigations ADD COLUMN reminded_at TEXT;
ALTER TABLE investigations ADD COLUMN resolved_at TEXT;
CREATE INDEX investigations_untaken ON investigations (paged_at) WHERE ack_at IS NULL AND resolved_at IS NULL;

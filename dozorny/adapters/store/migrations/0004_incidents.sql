-- Склейка алертов в один инцидент.
-- group_key: по чему алерт склеивается с соседями, например service=shop. Пусто: склеивать не с чем.
-- merged_into: номер расследования, в котором этот алерт разобран вместе с другими. Своего отчёта у него нет.

ALTER TABLE investigations ADD COLUMN group_key TEXT;
ALTER TABLE investigations ADD COLUMN merged_into INTEGER REFERENCES investigations (id) ON DELETE SET NULL;
CREATE INDEX investigations_group ON investigations (status, group_key);
CREATE INDEX investigations_merged ON investigations (merged_into);

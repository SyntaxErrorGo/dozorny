-- Карта системы: результат каждого осмотра. Хранится история, используется последняя запись.

CREATE TABLE system_maps (
    id            INTEGER PRIMARY KEY,
    discovered_at TEXT NOT NULL,
    map_json      TEXT NOT NULL
);

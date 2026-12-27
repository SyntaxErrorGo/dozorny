-- Что менялось в системе: разница между двумя снимками карты.
-- Новый образ, перезапуск, пропавший сервис. Показывается в разборе алерта и на карте.

CREATE TABLE changes (
    id        INTEGER PRIMARY KEY,
    at        TEXT NOT NULL,
    namespace TEXT NOT NULL,
    name      TEXT NOT NULL,
    text      TEXT NOT NULL
);
CREATE INDEX changes_at ON changes (at);

#!/bin/sh
# Ломает стенд: Запись в базу стала медленной
cd "$(dirname "$0")/../../../stand" || exit 1
docker compose exec -T db psql -U shop -d shop -v ON_ERROR_STOP=1 -c 'CREATE OR REPLACE FUNCTION slow_insert() RETURNS trigger AS $f$ BEGIN PERFORM pg_sleep(1.3); RETURN NEW; END $f$ LANGUAGE plpgsql' -c 'CREATE TRIGGER slow BEFORE INSERT ON orders FOR EACH ROW EXECUTE FUNCTION slow_insert()'

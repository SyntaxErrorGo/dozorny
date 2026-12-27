#!/bin/sh
# Ломает стенд: Таблица заблокирована
cd "$(dirname "$0")/../../../stand" || exit 1
docker compose exec -d db psql -U shop -d shop -c "BEGIN; LOCK TABLE orders IN ACCESS EXCLUSIVE MODE; SELECT pg_sleep(200); COMMIT;"

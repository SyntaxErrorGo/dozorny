#!/bin/sh
# Ломает стенд: Сервису сменили пароль от базы
cd "$(dirname "$0")/../../../stand" || exit 1
docker compose exec -T db psql -U shop -d shop -v ON_ERROR_STOP=1 -c "ALTER ROLE app PASSWORD 'rotated-by-mistake'"

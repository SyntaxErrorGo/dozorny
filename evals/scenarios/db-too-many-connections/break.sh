#!/bin/sh
# Ломает стенд: Кончились соединения с базой
cd "$(dirname "$0")/../../../stand" || exit 1
docker compose exec -d db sh -c 'for i in $(seq 1 97); do psql -U app -d shop -c "SELECT pg_sleep(260)" & done; wait'

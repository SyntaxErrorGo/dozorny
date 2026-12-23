#!/bin/sh
# Чинит стенд после сценария
cd "$(dirname "$0")/../../../stand" || exit 1
docker compose exec -T db psql -U shop -d shop -v ON_ERROR_STOP=1 -c "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE query LIKE '%LOCK TABLE%' AND pid <> pg_backend_pid()"

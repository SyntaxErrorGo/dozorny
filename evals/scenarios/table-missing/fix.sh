#!/bin/sh
# Чинит стенд после сценария
cd "$(dirname "$0")/../../../stand" || exit 1
docker compose exec -T db psql -U shop -d shop -v ON_ERROR_STOP=1 -c 'ALTER TABLE orders_old RENAME TO orders'

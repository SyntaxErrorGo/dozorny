#!/bin/sh
# Чинит стенд после сценария
cd "$(dirname "$0")/../../../stand" || exit 1
docker compose exec -T -e PGOPTIONS='-c default_transaction_read_only=off' db psql -U shop -d shop -v ON_ERROR_STOP=1 -c 'ALTER DATABASE shop SET default_transaction_read_only = off'

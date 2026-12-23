#!/bin/sh
# Ломает стенд: База перешла в режим только для чтения
cd "$(dirname "$0")/../../../stand" || exit 1
docker compose exec -T db psql -U shop -d shop -v ON_ERROR_STOP=1 -c 'ALTER DATABASE shop SET default_transaction_read_only = on'

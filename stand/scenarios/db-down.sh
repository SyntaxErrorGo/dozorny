#!/bin/sh
# Сценарий: база данных упала. Ожидаемая причина в отчёте: shop не может подключиться к Postgres.
cd "$(dirname "$0")/.." && docker compose stop db
echo "База остановлена. Алерт сработает примерно через минуту. Починить: docker compose start db"

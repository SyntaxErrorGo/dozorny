#!/bin/sh
# Сценарий: таблица заблокирована долгой транзакцией. Ожидаемая причина: запросы упираются в statement timeout.
cd "$(dirname "$0")/.." && docker compose exec -d db psql -U shop -c "BEGIN; LOCK TABLE orders IN ACCESS EXCLUSIVE MODE; SELECT pg_sleep(240); COMMIT;"
echo "Таблица orders заблокирована на 4 минуты. Алерт сработает примерно через минуту."

#!/bin/bash
# Записывает сценарии со стенда: ломает, ждёт расследование, сохраняет его данные в case.json, чинит.
# Запуск: evals/record.sh            все сценарии
#         evals/record.sh db-down    только названные
# Стенд должен быть поднят (make up, make model). Один сценарий занимает около шести минут.
set -u
cd "$(dirname "$0")/.." || exit 1
API=http://localhost:18080/api/investigations
AUTH="Authorization: Bearer stand-only-token"
SETTLE=${SETTLE:-200}   # секунд здоровой работы перед поломкой: окно сбора должно быть чистым
COMPOSE="docker compose -f stand/docker-compose.yml"

# номер последнего завершённого расследования с таким алертом, 0 если нет
last_done() {
  curl -sf -H "$AUTH" "$API?limit=500" | python3 -c '
import json, sys
name = sys.argv[1]
ids = [i["id"] for i in json.load(sys.stdin) if i["alert_name"] == name and i["status"] == "done"]
print(max(ids, default=0))' "$1"
}

names=("$@")
[ ${#names[@]} -eq 0 ] && names=($(ls evals/scenarios))
curl -sf localhost:18080/healthz >/dev/null || { echo "стенд не отвечает, сначала make up"; exit 1; }

echo "жду $SETTLE с здоровой работы перед первым сценарием"
sleep "$SETTLE"
for name in "${names[@]}"; do
  dir=evals/scenarios/$name
  [ -f "$dir/scenario.yaml" ] || { echo "$name: такого сценария нет"; continue; }
  alert=$(sed -n 's/^alert: *//p' "$dir/scenario.yaml")
  before=$(last_done "$alert")
  echo "=== $name: ломаю, жду алерт $alert"
  "$dir/break.sh" >/dev/null 2>&1 || echo "$name: break.sh завершился с ошибкой"
  id=0
  for _ in $(seq 1 80); do
    sleep 5
    id=$(last_done "$alert")
    [ "$id" -gt "$before" ] && break
  done
  if [ "$id" -gt "$before" ]; then
    $COMPOSE exec -T dozorny dozorny export "$id" > "$dir/case.json" && echo "$name: записано расследование №$id"
    curl -sf -H "$AUTH" "$API/$id" | python3 -c 'import json,sys; print(json.load(sys.stdin)["report"])'
  else
    echo "$name: РАССЛЕДОВАНИЕ НЕ ПРИШЛО, сценарий не записан"
  fi
  "$dir/fix.sh" >/dev/null 2>&1 || echo "$name: fix.sh завершился с ошибкой"
  echo "жду $SETTLE с, пока стенд придёт в норму"
  sleep "$SETTLE"
done

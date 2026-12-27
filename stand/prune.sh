#!/bin/sh
# Убирает старые сборки dozorny. Каждая пересборка оставляет безымянную цепочку слоёв, и за день
# они съедают гигабайты. Трогает только образы без имени, в истории которых виден наш Dockerfile:
# чужие образы и образы с именами остаются.
removed=0
while :; do
  n=0
  for id in $(docker images -f dangling=true -q); do
    if docker history --no-trunc --format '{{.CreatedBy}}' "$id" 2>/dev/null |
      grep -qE 'RUFF_CACHE_DIR|in \./dozorny|ENTRYPOINT \["dozorny"\]'; then
      docker rmi "$id" >/dev/null 2>&1 && n=$((n + 1))
    fi
  done
  removed=$((removed + n))
  [ "$n" -eq 0 ] && break
done
[ "$removed" -gt 0 ] && echo "убрано старых слоёв сборки: $removed"
exit 0

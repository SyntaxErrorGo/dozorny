#!/bin/sh
# Ломает стенд: База остановлена
cd "$(dirname "$0")/../../../stand" || exit 1
docker compose stop db

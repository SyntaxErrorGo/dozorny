#!/bin/sh
# Ломает стенд: Сам сервис не запущен
cd "$(dirname "$0")/../../../stand" || exit 1
docker compose stop shop

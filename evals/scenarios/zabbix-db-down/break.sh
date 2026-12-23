#!/bin/sh
# Ломает стенд: база остановлена, проблему замечает Zabbix (нужен make zabbix)
cd "$(dirname "$0")/../../../stand" || exit 1
docker compose stop db

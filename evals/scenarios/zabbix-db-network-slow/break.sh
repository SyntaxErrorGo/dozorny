#!/bin/sh
# Ломает стенд: сеть до базы стала медленной, проблему замечает Zabbix (нужен make zabbix)
cd "$(dirname "$0")/../../../stand" || exit 1
docker compose --profile tools run --rm netem tc qdisc replace dev eth0 root netem delay 150ms

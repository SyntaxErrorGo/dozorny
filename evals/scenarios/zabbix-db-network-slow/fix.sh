#!/bin/sh
# Чинит стенд после сценария
cd "$(dirname "$0")/../../../stand" || exit 1
docker compose --profile tools run --rm netem tc qdisc del dev eth0 root

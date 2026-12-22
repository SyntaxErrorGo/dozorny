"""Командная строка: dozorny serve, dozorny check-config."""

from __future__ import annotations

import argparse
import logging
import sys

from . import config, wiring


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="dozorny", description="Диагност алертов")
    parser.add_argument("-c", "--config", help="путь к конфигу, по умолчанию $DOZORNY_CONFIG или config.yaml")
    sub = parser.add_subparsers(dest="command")
    serve = sub.add_parser("serve", help="запустить сервис")
    serve.add_argument("--host", default="0.0.0.0")
    serve.add_argument("--port", type=int, default=8080)
    sub.add_parser("check-config", help="проверить конфиг и выйти")
    args = parser.parse_args(argv)

    try:
        deps = wiring.build(config.load(args.config))
    except config.ConfigError as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 2

    if args.command == "check-config":
        print(
            f"Конфиг в порядке. Источники: {[c.name for c in deps.collectors]}, "
            f"каналы: {[n.name for n in deps.notifiers]}, модель: {deps.reasoner.model}"
        )
        return 0

    import uvicorn

    from .api.app import create_app

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    # httpx на уровне INFO пишет полный URL запроса, а в URL Telegram лежит токен бота
    logging.getLogger("httpx").setLevel(logging.WARNING)
    host, port = (args.host, args.port) if args.command == "serve" else ("0.0.0.0", 8080)
    uvicorn.run(create_app(deps), host=host, port=port, log_config=None)
    return 0

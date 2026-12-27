"""Командная строка: dozorny serve, dozorny check-config."""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from importlib import metadata
from pathlib import Path

from . import config, evals, wiring
from .core import links
from .core.pipeline import reason
from .core.worker import Worker


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="dozorny", description="Диагност алертов")
    parser.add_argument("--version", action="version", version=f"dozorny {metadata.version('dozorny')}")
    parser.add_argument("-c", "--config", help="путь к конфигу, по умолчанию $DOZORNY_CONFIG или config.yaml")
    sub = parser.add_subparsers(dest="command")
    serve = sub.add_parser("serve", help="запустить сервис")
    serve.add_argument("--host", default="0.0.0.0")
    serve.add_argument("--port", type=int, default=8080)
    sub.add_parser("check-config", help="проверить конфиг и выйти")
    sub.add_parser("discover", help="осмотреть систему и сохранить её карту")
    export = sub.add_parser("export", help="напечатать данные расследования в формате сценария для eval")
    export.add_argument("id", type=int, help="номер расследования")
    ev = sub.add_parser("eval", help="прогнать записанные сценарии через модель и посчитать точность")
    ev.add_argument("dir", help="каталог со сценариями")
    ev.add_argument("--times", type=int, default=3, help="сколько раз спросить модель по каждому сценарию")
    ev.add_argument("--model", help="другая модель вместо той, что в конфиге")
    ev.add_argument("--only", nargs="*", help="имена сценариев, если нужны не все")
    replay = sub.add_parser("replay", help="повторить разбор на сохранённых данных, ничего не сохраняя")
    replay.add_argument("id", type=int, help="номер расследования")
    replay.add_argument("--times", type=int, default=1, help="сколько раз спросить модель")
    args = parser.parse_args(argv)

    checking = args.command in ("check-config", "eval")  # этим командам база не нужна
    try:
        deps = wiring.build(config.load(args.config), open_store=not checking)
    except config.ConfigError as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 2

    if args.command == "check-config":
        w = deps.worker
        if deps.origin == "empty":
            print(
                "Конфига нет, адреса не заданы. Сервис запустится и будет ждать адрес Prometheus на экране подключения."
            )
            return 0
        print(
            f"Конфиг в порядке. Источники: {[c.name for c in w.collectors]}, "
            f"каналы: {[n.name for n in w.notifiers]}, плейбуки: {[p.name for p in w.playbooks]}, "
            f"модель: {w.reasoner.model}, секрет вебхука: {'задан' if deps.token else 'НЕ ЗАДАН'}"
        )
        return 0

    if args.command == "replay":
        return _replay(deps.worker, args.id, args.times)
    if args.command == "discover":
        system_map = asyncio.run(deps.refresh_map())
        if system_map is None:
            print(
                "Ошибка: осмотр не настроен. Нужны discovery.namespaces и источник kubernetes "
                "или discovery.auto и источник prometheus",
                file=sys.stderr,
            )
            return 2
        system_map = links.apply(system_map, deps.worker.store.links())
        for namespace in system_map.namespaces:
            print(system_map.describe(namespace) or f"В namespace {namespace or '(без namespace)'} ничего не найдено")
        for note in system_map.notes:
            print("Внимание:", note)
        return 0
    if args.command == "export":
        loaded = deps.worker.store.load(args.id)
        if loaded is None:
            print(f"Ошибка: завершённого расследования №{args.id} в базе нет", file=sys.stderr)
            return 2
        print(evals.case_to_json(*loaded))
        return 0
    if args.command == "eval":
        return _eval(deps.worker, Path(args.dir), args.times, args.model, args.only)

    import uvicorn

    from .api.app import create_app

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    # httpx на уровне INFO пишет полный URL запроса, а в URL Telegram лежит токен бота
    logging.getLogger("httpx").setLevel(logging.WARNING)
    host, port = (args.host, args.port) if args.command == "serve" else ("0.0.0.0", 8080)
    uvicorn.run(create_app(deps), host=host, port=port, log_config=None)
    return 0


def _replay(worker: Worker, investigation_id: int, times: int) -> int:
    loaded = worker.store.load(investigation_id)
    if loaded is None:
        print(f"Ошибка: завершённого расследования №{investigation_id} в базе нет", file=sys.stderr)
        return 2
    alert, evidence, start, end = loaded
    for i in range(1, times + 1):
        outcome = asyncio.run(
            reason(alert, evidence, start=start, end=end, reasoner=worker.reasoner, playbooks=worker.playbooks)
        )
        print(f"----- прогон {i} из {times}: {outcome.result} -----\n{outcome.report}\n")
    return 0


def _eval(worker: Worker, root: Path, times: int, model: str | None, only: list[str] | None) -> int:
    if not root.is_dir():
        print(f"Ошибка: каталога {root} нет", file=sys.stderr)
        return 2
    scenarios = [s for s in evals.load_scenarios(root) if not only or s.name in only]
    if model:
        worker.reasoner.model = model
    progress = lambda line: print(line, file=sys.stderr, flush=True)  # noqa: E731
    results = asyncio.run(evals.run(scenarios, worker.reasoner, worker.playbooks, times, progress))
    print(evals.table(scenarios, results, worker.reasoner.model))
    return 0

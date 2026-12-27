"""Осмотр системы: каждый источник, который это умеет, дополняет общую карту."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import datetime

from ..ports import Discoverer
from .sysmap import SystemMap

log = logging.getLogger("dozorny.discovery")


async def discover(
    discoverers: Sequence[Discoverer], namespaces: Sequence[str], now: datetime, auto: bool = False
) -> SystemMap:
    """auto: namespace не заданы, источники сами решают, что считать сервисами."""
    system_map = SystemMap(discovered_at=now, namespaces=list(namespaces), auto=auto and not namespaces)
    for d in discoverers:
        try:
            await d.discover(system_map)
        except Exception as exc:  # один недоступный источник не должен оставить нас совсем без карты
            log.warning("осмотр через %s не удался: %s", d.name, exc)
            system_map.notes.append(f"{d.name}: осмотреть не удалось ({type(exc).__name__}: {exc})")
    return system_map

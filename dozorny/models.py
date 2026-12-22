from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone


@dataclass
class Alert:
    name: str
    status: str
    labels: dict[str, str]
    annotations: dict[str, str]
    starts_at: datetime
    fingerprint: str

    @classmethod
    def from_alertmanager(cls, raw: dict) -> "Alert":
        labels = raw.get("labels") or {}
        starts = raw.get("startsAt") or ""
        try:
            starts_at = datetime.fromisoformat(starts.replace("Z", "+00:00"))
        except ValueError:
            starts_at = datetime.now(timezone.utc)
        return cls(
            name=labels.get("alertname", "unknown"),
            status=raw.get("status", "firing"),
            labels=labels,
            annotations=raw.get("annotations") or {},
            starts_at=starts_at,
            fingerprint=raw.get("fingerprint") or "|".join(f"{k}={v}" for k, v in sorted(labels.items())),
        )


@dataclass
class Evidence:
    """Кусок данных от одного источника, уже сжатый до текста для модели."""

    source: str
    title: str
    text: str
    stats: dict[str, int] = field(default_factory=dict)
    ok: bool = True

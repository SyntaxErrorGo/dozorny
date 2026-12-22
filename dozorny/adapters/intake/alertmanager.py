"""Приём вебхука Prometheus Alertmanager."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from ...core.models import Alert


class AlertmanagerIntake:
    name = "alertmanager"

    def parse(self, payload: dict[str, Any]) -> list[Alert]:
        return [self._one(raw) for raw in payload.get("alerts") or []]

    @staticmethod
    def _one(raw: dict[str, Any]) -> Alert:
        labels = {str(k): str(v) for k, v in (raw.get("labels") or {}).items()}
        try:
            starts_at = datetime.fromisoformat(str(raw.get("startsAt", "")).replace("Z", "+00:00"))
        except ValueError:
            starts_at = datetime.now(UTC)
        if starts_at.tzinfo is None:
            starts_at = starts_at.replace(tzinfo=UTC)
        fingerprint = raw.get("fingerprint") or "|".join(f"{k}={v}" for k, v in sorted(labels.items()))
        return Alert(
            name=labels.get("alertname", "unknown"),
            status=str(raw.get("status", "firing")),
            labels=labels,
            annotations={str(k): str(v) for k, v in (raw.get("annotations") or {}).items()},
            starts_at=starts_at,
            fingerprint=str(fingerprint),
        )

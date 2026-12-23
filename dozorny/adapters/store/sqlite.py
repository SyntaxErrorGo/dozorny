"""Хранилище на SQLite: один файл, без отдельного сервера. Весь SQL проекта живёт здесь."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict
from datetime import datetime
from importlib import resources
from pathlib import Path
from typing import Any

from ...core.models import Alert, Evidence, Outcome
from ...redact import redact


def _iso(dt: datetime) -> str:
    return dt.isoformat()


def _alert_to_json(alert: Alert) -> str:
    return json.dumps(
        {
            "name": alert.name,
            "status": alert.status,
            "labels": alert.labels,
            "annotations": alert.annotations,
            "starts_at": _iso(alert.starts_at),
            "fingerprint": alert.fingerprint,
        },
        ensure_ascii=False,
    )


def _alert_from_json(text: str) -> Alert:
    raw = json.loads(text)
    return Alert(
        name=raw["name"],
        status=raw["status"],
        labels=raw["labels"],
        annotations=raw["annotations"],
        starts_at=datetime.fromisoformat(raw["starts_at"]),
        fingerprint=raw["fingerprint"],
    )


class SQLiteStore:
    def __init__(self, path: str):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        # isolation_level=None: транзакциями управляем сами, каждая отдельная команда сохраняется сразу
        # check_same_thread=False: соединение создаётся при сборке приложения, а работает с ним цикл событий.
        # Обращения всё равно идут строго по одному, потому что цикл событий однопоточный.
        self._db = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode = WAL")
        self._db.execute("PRAGMA foreign_keys = ON")
        self._db.execute("PRAGMA busy_timeout = 5000")
        self.migrate()

    def migrate(self) -> int:
        """Применяет миграции, которых в базе ещё нет. Номер версии хранится в PRAGMA user_version."""
        current = int(self._db.execute("PRAGMA user_version").fetchone()[0])
        files = sorted(
            (f for f in resources.files("dozorny.adapters.store.migrations").iterdir() if f.name.endswith(".sql")),
            key=lambda f: f.name,
        )
        for f in files:
            number = int(f.name.split("_", 1)[0])
            if number <= current:
                continue
            script = f.read_text(encoding="utf-8")
            # executescript сам завершает открытую транзакцию, поэтому версию пишем в том же скрипте
            self._db.executescript(f"BEGIN;\n{script}\nPRAGMA user_version = {number};\nCOMMIT;")
            current = number
        return current

    def close(self) -> None:
        self._db.close()

    # --- очередь ---

    def enqueue(self, alert: Alert, now: datetime) -> int:
        cur = self._db.execute(
            "INSERT INTO investigations (fingerprint, alert_name, alert_json, status, created_at) "
            "VALUES (?, ?, ?, 'queued', ?)",
            (alert.fingerprint, alert.name, _alert_to_json(alert), _iso(now)),
        )
        return int(cur.lastrowid or 0)

    def last_seen(self, fingerprint: str) -> datetime | None:
        row = self._db.execute(
            "SELECT max(created_at) AS at FROM investigations WHERE fingerprint = ?", (fingerprint,)
        ).fetchone()
        return datetime.fromisoformat(row["at"]) if row and row["at"] else None

    def claim(self, now: datetime) -> tuple[int, Alert] | None:
        row = self._db.execute(
            "UPDATE investigations SET status = 'running', started_at = ?, attempts = attempts + 1 "
            "WHERE id = (SELECT id FROM investigations WHERE status = 'queued' ORDER BY id LIMIT 1) "
            "RETURNING id, alert_json",
            (_iso(now),),
        ).fetchone()
        return (int(row["id"]), _alert_from_json(row["alert_json"])) if row else None

    def complete(self, investigation_id: int, outcome: Outcome, now: datetime) -> None:
        diagnosis = json.dumps(asdict(outcome.diagnosis), ensure_ascii=False) if outcome.diagnosis else None
        checks = json.dumps([asdict(c) for c in outcome.checks], ensure_ascii=False)
        self._db.execute("BEGIN")
        try:
            self._db.execute(
                "UPDATE investigations SET status = 'done', result = ?, finished_at = ?, window_start = ?, "
                "window_end = ?, playbook = ?, model = ?, prompt_version = ?, prompt_tokens = ?, "
                "completion_tokens = ?, llm_seconds = ?, masked = ? WHERE id = ?",
                (
                    outcome.result,
                    _iso(now),
                    _iso(outcome.window_start),
                    _iso(outcome.window_end),
                    outcome.playbook,
                    outcome.model,
                    outcome.prompt_version,
                    outcome.prompt_tokens,
                    outcome.completion_tokens,
                    outcome.llm_seconds,
                    outcome.masked,
                    investigation_id,
                ),
            )
            for ev in outcome.evidence:
                # выжимка маскируется ещё раз на входе в базу: сюда не должно попасть ничего сырого
                self._db.execute(
                    "INSERT INTO evidence (investigation_id, source, title, text, stats_json, ok) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (investigation_id, ev.source, ev.title, redact(ev.text).text, json.dumps(ev.stats), int(ev.ok)),
                )
            self._db.execute(
                "INSERT OR REPLACE INTO reports (investigation_id, diagnosis_json, text, checks_json) "
                "VALUES (?, ?, ?, ?)",
                (investigation_id, diagnosis, outcome.report, checks),
            )
            self._db.execute("COMMIT")
        except BaseException:
            self._db.execute("ROLLBACK")
            raise

    def fail(self, investigation_id: int, error: str, now: datetime) -> None:
        self._db.execute(
            "UPDATE investigations SET status = 'failed', error = ?, finished_at = ? WHERE id = ?",
            (redact(error).text[:2000], _iso(now), investigation_id),
        )

    def recover(self, max_attempts: int, now: datetime) -> tuple[int, int]:
        dropped = self._db.execute(
            "UPDATE investigations SET status = 'failed', finished_at = ?, "
            "error = 'сервис перезапускался во время расследования слишком много раз' "
            "WHERE status = 'running' AND attempts >= ?",
            (_iso(now), max_attempts),
        ).rowcount
        requeued = self._db.execute("UPDATE investigations SET status = 'queued' WHERE status = 'running'").rowcount
        return requeued, dropped

    def purge(self, before: datetime) -> int:
        return self._db.execute(
            "DELETE FROM investigations WHERE status IN ('done', 'failed') AND created_at < ?", (_iso(before),)
        ).rowcount

    # --- чтение и оценки ---

    def get(self, investigation_id: int) -> dict[str, Any] | None:
        row = self._db.execute("SELECT * FROM investigations WHERE id = ?", (investigation_id,)).fetchone()
        if row is None:
            return None
        item = dict(row)
        item["alert"] = json.loads(item.pop("alert_json"))
        report = self._db.execute(
            "SELECT diagnosis_json, text, checks_json FROM reports WHERE investigation_id = ?", (investigation_id,)
        ).fetchone()
        item["report"] = report["text"] if report else None
        item["diagnosis"] = json.loads(report["diagnosis_json"]) if report and report["diagnosis_json"] else None
        # у расследований, сделанных до появления этого поля, проверки есть только в тексте отчёта
        item["checks"] = json.loads(report["checks_json"]) if report and report["checks_json"] else None
        item["evidence"] = [
            {**dict(r), "stats": json.loads(r["stats_json"]), "ok": bool(r["ok"])}
            for r in self._db.execute(
                "SELECT source, title, text, stats_json, ok FROM evidence WHERE investigation_id = ? ORDER BY id",
                (investigation_id,),
            )
        ]
        for ev in item["evidence"]:
            del ev["stats_json"]
        item["feedback"] = [
            dict(r)
            for r in self._db.execute(
                "SELECT verdict, comment, author, created_at FROM feedback WHERE investigation_id = ? ORDER BY id",
                (investigation_id,),
            )
        ]
        return item

    def load(self, investigation_id: int) -> tuple[Alert, list[Evidence], datetime, datetime] | None:
        row = self._db.execute(
            "SELECT alert_json, window_start, window_end FROM investigations WHERE id = ? AND status = 'done'",
            (investigation_id,),
        ).fetchone()
        if row is None:
            return None
        evidence = [
            Evidence(r["source"], r["title"], r["text"], json.loads(r["stats_json"]), bool(r["ok"]))
            for r in self._db.execute(
                "SELECT source, title, text, stats_json, ok FROM evidence WHERE investigation_id = ? ORDER BY id",
                (investigation_id,),
            )
        ]
        start, end = datetime.fromisoformat(row["window_start"]), datetime.fromisoformat(row["window_end"])
        return _alert_from_json(row["alert_json"]), evidence, start, end

    def recent(self, limit: int) -> list[dict[str, Any]]:
        rows = self._db.execute(
            "SELECT i.id, i.alert_name, i.alert_json, i.status, i.result, i.created_at, i.finished_at, i.model, "
            "i.playbook, r.diagnosis_json, "
            "(SELECT verdict FROM feedback f WHERE f.investigation_id = i.id ORDER BY f.id DESC LIMIT 1) AS verdict "
            "FROM investigations i LEFT JOIN reports r ON r.investigation_id = i.id ORDER BY i.id DESC LIMIT ?",
            (limit,),
        )
        items = []
        for row in rows:
            item = dict(row)
            item["labels"] = json.loads(item.pop("alert_json"))["labels"]
            diagnosis = json.loads(item.pop("diagnosis_json") or "null") or {}
            claims = diagnosis.get("evidence") or []
            item["cause"] = diagnosis.get("cause")
            item["confidence"] = diagnosis.get("confidence")
            item["quotes_verified"] = sum(1 for c in claims if c.get("verified"))
            item["quotes_total"] = len(claims)
            items.append(item)
        return items

    def save_map(self, data: dict[str, Any], now: datetime) -> None:
        self._db.execute(
            "INSERT INTO system_maps (discovered_at, map_json) VALUES (?, ?)",
            (_iso(now), json.dumps(data, ensure_ascii=False)),
        )
        # старые карты не нужны: оставляем десять последних
        self._db.execute(
            "DELETE FROM system_maps WHERE id NOT IN (SELECT id FROM system_maps ORDER BY id DESC LIMIT 10)"
        )

    def latest_map(self) -> dict[str, Any] | None:
        row = self._db.execute("SELECT map_json FROM system_maps ORDER BY id DESC LIMIT 1").fetchone()
        return json.loads(row["map_json"]) if row else None

    def add_feedback(self, investigation_id: int, verdict: str, comment: str, author: str, now: datetime) -> bool:
        exists = self._db.execute("SELECT 1 FROM investigations WHERE id = ?", (investigation_id,)).fetchone()
        if not exists:
            return False
        self._db.execute(
            "INSERT INTO feedback (investigation_id, verdict, comment, author, created_at) VALUES (?, ?, ?, ?, ?)",
            (investigation_id, verdict, comment, author, _iso(now)),
        )
        return True

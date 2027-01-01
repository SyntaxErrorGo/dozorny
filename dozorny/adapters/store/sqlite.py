"""Хранилище на SQLite: один файл, без отдельного сервера. Весь SQL проекта живёт здесь."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from dataclasses import asdict
from datetime import datetime, timedelta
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

    def enqueue(self, alert: Alert, now: datetime, group_key: str | None = None, merged_into: int | None = None) -> int:
        cur = self._db.execute(
            "INSERT INTO investigations (fingerprint, alert_name, alert_json, status, created_at, group_key, "
            "merged_into) VALUES (?, ?, ?, 'queued', ?, ?, ?)",
            (alert.fingerprint, alert.name, _alert_to_json(alert), _iso(now), group_key, merged_into),
        )
        return int(cur.lastrowid or 0)

    def open_incident(self, group_key: str, since: datetime) -> int | None:
        row = self._db.execute(
            "SELECT id FROM investigations WHERE group_key = ? AND merged_into IS NULL "
            "AND status IN ('running', 'done') AND created_at >= ? ORDER BY id DESC LIMIT 1",
            (group_key, _iso(since)),
        ).fetchone()
        return int(row["id"]) if row else None

    def claim_late(self, now: datetime) -> tuple[int, Alert, int] | None:
        row = self._db.execute(
            "UPDATE investigations SET status = 'done', result = 'merged', finished_at = ? "
            "WHERE id = (SELECT id FROM investigations WHERE status = 'queued' AND merged_into IS NOT NULL "
            "ORDER BY id LIMIT 1) RETURNING id, alert_json, merged_into",
            (_iso(now),),
        ).fetchone()
        return (int(row["id"]), _alert_from_json(row["alert_json"]), int(row["merged_into"])) if row else None

    def last_seen(self, fingerprint: str) -> datetime | None:
        row = self._db.execute(
            "SELECT max(created_at) AS at FROM investigations WHERE fingerprint = ?", (fingerprint,)
        ).fetchone()
        return datetime.fromisoformat(row["at"]) if row and row["at"] else None

    def claim(self, now: datetime, hold: timedelta = timedelta(0)) -> tuple[int, Alert, list[Alert]] | None:
        # Без ожидания берём любой алерт из очереди и на часы не смотрим: так сбитое время не остановит разбор.
        ready_before = _iso(now - hold) if hold > timedelta(0) else "9999"
        self._db.execute("BEGIN")
        try:
            # Главным становится алерт, который пришёл первым. Его номер и будет номером расследования.
            row = self._db.execute(
                "UPDATE investigations SET status = 'running', started_at = ?, attempts = attempts + 1 "
                "WHERE id = (SELECT id FROM investigations WHERE status = 'queued' AND merged_into IS NULL "
                "AND created_at <= ? ORDER BY id LIMIT 1) RETURNING id, alert_json, group_key",
                (_iso(now), ready_before),
            ).fetchone()
            if row is None:
                self._db.execute("COMMIT")
                return None
            leader = int(row["id"])
            if row["group_key"]:
                # Соседи с тем же ключом, успевшие прийти, своего расследования не получают.
                self._db.execute(
                    "UPDATE investigations SET status = 'done', result = 'merged', merged_into = ?, finished_at = ? "
                    "WHERE status = 'queued' AND merged_into IS NULL AND group_key = ? AND id != ?",
                    (leader, _iso(now), row["group_key"], leader),
                )
            # Читаем всех присоединённых, а не только что добавленных: после перезапуска посреди
            # расследования соседи уже помечены, и потерять их нельзя.
            related = [
                _alert_from_json(r["alert_json"])
                for r in self._db.execute(
                    "SELECT alert_json FROM investigations WHERE merged_into = ? ORDER BY id", (leader,)
                )
            ]
            self._db.execute("COMMIT")
        except BaseException:
            self._db.execute("ROLLBACK")
            raise
        return leader, _alert_from_json(row["alert_json"]), related

    def next_due(self) -> datetime | None:
        row = self._db.execute(
            "SELECT min(created_at) AS at FROM investigations WHERE status = 'queued' AND merged_into IS NULL"
        ).fetchone()
        return datetime.fromisoformat(row["at"]) if row and row["at"] else None

    def history(
        self, fingerprint: str, before_id: int, since: datetime, limit: int
    ) -> tuple[int, list[dict[str, Any]]]:
        # Присоединённые алерты тоже считаются срабатываниями, а причину и оценку берём у расследования,
        # в котором они были разобраны.
        where = "i.fingerprint = ? AND i.id < ? AND i.created_at >= ? AND i.status = 'done'"
        args = (fingerprint, before_id, _iso(since))
        total = int(self._db.execute(f"SELECT count(*) FROM investigations i WHERE {where}", args).fetchone()[0])
        rows = self._db.execute(
            "SELECT coalesce(i.merged_into, i.id) AS id, i.created_at, m.result, r.diagnosis_json, "
            "(SELECT verdict FROM feedback f WHERE f.investigation_id = m.id ORDER BY f.id DESC LIMIT 1) AS verdict "
            "FROM investigations i JOIN investigations m ON m.id = coalesce(i.merged_into, i.id) "
            f"LEFT JOIN reports r ON r.investigation_id = m.id WHERE {where} ORDER BY i.id DESC LIMIT ?",
            (*args, limit),
        )
        cases = []
        for row in rows:
            diagnosis = json.loads(row["diagnosis_json"] or "null") or {}
            cases.append(
                {
                    "id": int(row["id"]),
                    "created_at": row["created_at"],
                    "result": row["result"],
                    "cause": diagnosis.get("cause"),
                    "verdict": row["verdict"],
                }
            )
        return total, cases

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
                "INSERT OR REPLACE INTO reports (investigation_id, diagnosis_json, text, checks_json, prompt, answer) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    investigation_id,
                    diagnosis,
                    outcome.report,
                    checks,
                    redact(outcome.prompt).text or None,
                    redact(outcome.answer).text or None,
                ),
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
        self._db.execute("DELETE FROM changes WHERE at < ?", (_iso(before),))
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
            "SELECT diagnosis_json, text, checks_json, prompt, answer FROM reports WHERE investigation_id = ?",
            (investigation_id,),
        ).fetchone()
        item["report"] = report["text"] if report else None
        # у расследований, сделанных до появления этих полей, запроса и ответа модели в базе нет
        item["prompt"] = report["prompt"] if report else None
        item["answer"] = report["answer"] if report else None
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
        # алерты, которые были разобраны вместе с этим
        item["merged"] = [
            dict(r)
            for r in self._db.execute(
                "SELECT id, alert_name, created_at FROM investigations WHERE merged_into = ? ORDER BY id",
                (investigation_id,),
            )
        ]
        return item

    def load(self, investigation_id: int) -> tuple[Alert, list[Evidence], datetime, datetime] | None:
        row = self._db.execute(
            "SELECT alert_json, window_start, window_end FROM investigations WHERE id = ? AND status = 'done'",
            (investigation_id,),
        ).fetchone()
        if row is None or row["window_start"] is None:
            # у алерта, присоединённого к чужому расследованию, своих данных нет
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
            "i.playbook, i.merged_into, i.paged_at, i.ack_by, i.ack_at, i.resolved_at, r.diagnosis_json, "
            "(SELECT verdict FROM feedback f WHERE f.investigation_id = i.id ORDER BY f.id DESC LIMIT 1) AS verdict "
            "FROM investigations i LEFT JOIN reports r ON r.investigation_id = i.id ORDER BY i.id DESC LIMIT ?",
            (limit,),
        )
        items = []
        for row in rows:
            item = dict(row)
            alert = json.loads(item.pop("alert_json"))
            item["labels"], item["annotations"] = alert["labels"], alert.get("annotations") or {}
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

    def note_link(self, source: str, target: str, port: str, example: str, now: datetime) -> None:
        self._db.execute(
            "INSERT INTO links (source, target, port, example, first_seen, last_seen) VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (source, target) DO UPDATE SET seen = seen + 1, last_seen = excluded.last_seen, "
            "example = excluded.example, port = CASE WHEN excluded.port = '' THEN port ELSE excluded.port END",
            (source, target, port, redact(example).text, _iso(now), _iso(now)),
        )

    def links(self) -> list[dict[str, Any]]:
        rows = self._db.execute("SELECT source, target, port, example, seen, first_seen, last_seen FROM links")
        return [dict(r) for r in rows]

    def note_change(self, at: datetime, namespace: str, name: str, text: str) -> None:
        self._db.execute(
            "INSERT INTO changes (at, namespace, name, text) VALUES (?, ?, ?, ?)", (_iso(at), namespace, name, text)
        )

    def changes(
        self,
        since: datetime,
        until: datetime | None = None,
        limit: int = 200,
        service: tuple[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        where, args = "at >= ? AND at <= ?", [_iso(since), _iso(until) if until else "9999"]
        if service is not None:
            # отбор в самом запросе: иначе сосед, который перезапускается каждую минуту, вытеснит из выборки всех
            where += " AND namespace = ? AND name = ?"
            args += list(service)
        rows = self._db.execute(
            f"SELECT at, namespace, name, text FROM changes WHERE {where} ORDER BY at DESC, id DESC LIMIT ?",
            (*args, limit),
        )
        return [dict(r) for r in rows][::-1]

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

    # --- дежурство ---

    def mark_paged(self, investigation_id: int, now: datetime) -> None:
        self._db.execute(
            "UPDATE investigations SET paged_at = ? WHERE id = ? AND paged_at IS NULL", (_iso(now), investigation_id)
        )

    def acknowledge(self, investigation_id: int, who: str, via: str, now: datetime) -> dict[str, Any] | None:
        # условие в самом UPDATE: из двух одновременных нажатий запишется ровно одно
        changed = self._db.execute(
            "UPDATE investigations SET ack_by = ?, ack_at = ?, ack_via = ? WHERE id = ? AND ack_at IS NULL",
            (who, _iso(now), via, investigation_id),
        ).rowcount
        row = self._db.execute(
            "SELECT alert_name, ack_by, ack_at, ack_via FROM investigations WHERE id = ?", (investigation_id,)
        ).fetchone()
        if row is None:
            return None
        return {
            "alert_name": row["alert_name"],
            "by": row["ack_by"],
            "at": row["ack_at"],
            "via": row["ack_via"],
            "fresh": changed == 1,
        }

    def untaken(self, limit: int = 50) -> list[dict[str, Any]]:
        rows = self._db.execute(
            "SELECT i.id, i.alert_name, i.paged_at, i.reminders, r.diagnosis_json FROM investigations i "
            "LEFT JOIN reports r ON r.investigation_id = i.id "
            "WHERE i.paged_at IS NOT NULL AND i.ack_at IS NULL AND i.resolved_at IS NULL "
            "ORDER BY i.paged_at LIMIT ?",
            (limit,),
        )
        items = []
        for row in rows:
            item = dict(row)
            item["cause"] = (json.loads(item.pop("diagnosis_json") or "null") or {}).get("cause")
            items.append(item)
        return items

    def note_reminders(self, investigation_ids: Sequence[int], now: datetime) -> None:
        for investigation_id in investigation_ids:
            self._db.execute(
                "UPDATE investigations SET reminders = reminders + 1, reminded_at = ? WHERE id = ?",
                (_iso(now), investigation_id),
            )

    def settle(self, fingerprint: str, now: datetime) -> int:
        # Отмечаем те расследования по этому алерту, о которых напоминают или ещё напомнят: отчёт ушёл дежурным
        # либо разбор пока в очереди. Старые законченные не трогаем, им это время приписывать незачем.
        return self._db.execute(
            "UPDATE investigations SET resolved_at = ? WHERE fingerprint = ? AND resolved_at IS NULL "
            "AND (paged_at IS NOT NULL OR status IN ('queued', 'running'))",
            (_iso(now), fingerprint),
        ).rowcount

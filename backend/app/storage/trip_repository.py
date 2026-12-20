"""Persistence for task records, history summaries and immutable plan snapshots."""

import json
import sqlite3
from datetime import datetime
from pathlib import Path

from loguru import logger

from .database import DATA_DIR, connect, get_default_db_path, initialize_database


class RevisionConflict(Exception):
    """The saved plan changed since the editor opened it."""


def _encode(value) -> str | None:
    return json.dumps(value, ensure_ascii=False) if value is not None else None


def _decode_task(row: sqlite3.Row) -> dict:
    task = dict(row)
    for field in ("request_payload", "result"):
        value = task.pop(f"{field}_json")
        task[field] = json.loads(value) if value is not None else None
    task["is_preview"] = bool(task["is_preview"])
    return task


def _history_item(task: dict) -> dict | None:
    result = task["result"] or {}
    plan = result.get("data") or {}
    request = task["request_payload"] or {}
    city = plan.get("city") or request.get("city") or ""
    cities = plan.get("cities") or []
    if not city and not cities:
        return None
    days = plan.get("days") or []
    return {
        "plan_id": task["plan_id"],
        "task_id": task["task_id"],
        "city": " → ".join(cities) if len(cities) > 1 else city,
        "cities": cities,
        "start_date": plan.get("start_date") or request.get("start_date") or "",
        "end_date": plan.get("end_date") or request.get("end_date") or "",
        "travel_days": request.get("travel_days") or (len(days) if isinstance(days, list) else 0),
        "updated_at": datetime.fromisoformat(task["updated_at"]).isoformat(timespec="seconds"),
        "overall_suggestions": plan.get("overall_suggestions") or result.get("message") or "",
    }


_INSERT_TASK = """
    INSERT INTO trip_tasks (
        task_id, plan_id, status, stage, progress, message, result_json, error,
        request_payload_json, is_preview, created_at, updated_at
    ) VALUES (
        :task_id, :plan_id, :status, :stage, :progress, :message, :result_json, :error,
        :request_payload_json, :is_preview, :created_at, :updated_at
    )
"""


def _task_values(task: dict) -> dict:
    now = datetime.now().isoformat(timespec="microseconds")
    return {
        "task_id": task["task_id"],
        "plan_id": task.get("plan_id") or task["task_id"],
        "status": task.get("status", "processing"),
        "stage": task.get("stage", "submitted"),
        "progress": task.get("progress", 0),
        "message": task.get("message", ""),
        "result_json": _encode(task.get("result")),
        "error": task.get("error"),
        "request_payload_json": _encode(task.get("request_payload")),
        "is_preview": int(bool(task.get("is_preview"))),
        "created_at": task.get("created_at") or now,
        "updated_at": task.get("updated_at") or now,
    }


def _insert_revision(db: sqlite3.Connection, plan_id: str, revision: int, plan: dict,
                     graph: dict | None, summary: str, created_at: str, *, seed: bool = False) -> None:
    sql = """
        INSERT INTO trip_revisions
            (plan_id, revision, plan_json, graph_json, change_summary, created_at)
        VALUES (?, ?, ?, ?, ?, ?)
    """
    if seed:
        sql += " ON CONFLICT(plan_id, revision) DO NOTHING"
    db.execute(sql, (plan_id, revision, _encode(plan), _encode(graph), summary, created_at))


class TripRepository:
    def __init__(self, db_path: Path | str | None = None):
        self.db_path = Path(db_path) if db_path is not None else get_default_db_path()
        # APP_DB_PATH relocates SQLite, but legacy application files remain under backend/data.
        self.legacy_dir = (DATA_DIR if db_path is None else self.db_path.parent) / "trip_tasks"
        initialize_database(self.db_path)

    def upsert_task(self, task_record: dict, *, revision_summary: str | None = None,
                    expected_revision: int | None = None, expected_status: str | None = None) -> None:
        """A non-None summary appends the result snapshot in the same transaction."""
        values = _task_values(task_record)
        with connect(self.db_path) as db:
            if expected_revision is not None or expected_status is not None:
                # Serialize the revision check and write, even across separate connections.
                db.execute("BEGIN IMMEDIATE")
                row = db.execute("SELECT result_json, status FROM trip_tasks WHERE task_id=?",
                                 (values["task_id"],)).fetchone()
                if not row or (expected_status is not None and row["status"] != expected_status):
                    raise RevisionConflict()
                if expected_revision is not None and (
                        not row["result_json"] or json.loads(row["result_json"]).get("revision", 1) != expected_revision):
                    raise RevisionConflict()

            db.execute(_INSERT_TASK + """
                ON CONFLICT(task_id) DO UPDATE SET
                    plan_id=excluded.plan_id, status=excluded.status, stage=excluded.stage,
                    progress=excluded.progress, message=excluded.message,
                    result_json=excluded.result_json, error=excluded.error,
                    request_payload_json=excluded.request_payload_json,
                    is_preview=excluded.is_preview, updated_at=excluded.updated_at
            """, values)
            if revision_summary is not None:
                result = task_record["result"]
                _insert_revision(db, values["plan_id"], result.get("revision", 1), result["data"],
                                 result.get("graph_data"), revision_summary, values["updated_at"])
                db.execute("DELETE FROM trip_repair_proofs WHERE plan_id=? AND revision<?",
                           (values["plan_id"], result.get("revision", 1)))

    def remember_repair(self, plan_id: str, revision: int, digest: str):
        # A preview stores only a checksum, never the proposed itinerary or the explanation.
        with connect(self.db_path) as db:
            db.execute("""INSERT OR IGNORE INTO trip_repair_proofs
                       SELECT plan_id, revision, ? FROM trip_revisions
                       WHERE plan_id=? AND revision=? AND revision=(
                           SELECT max(revision) FROM trip_revisions WHERE plan_id=?)""",
                       (digest, plan_id, revision, plan_id))

    def repair_proofs(self, plan_id: str, revision: int) -> set[str]:
        with connect(self.db_path) as db:
            return {row[0] for row in db.execute(
                "SELECT digest FROM trip_repair_proofs WHERE plan_id=? AND revision=?", (plan_id, revision))}

    def get_task(self, task_id: str) -> dict | None:
        with connect(self.db_path) as db:
            row = db.execute("SELECT * FROM trip_tasks WHERE task_id=?", (task_id,)).fetchone()
            return _decode_task(row) if row else None

    def get_plan_task(self, plan_id: str) -> dict | None:
        with connect(self.db_path) as db:
            row = db.execute("""
                SELECT * FROM trip_tasks
                WHERE plan_id=? AND status='completed' AND is_preview=0
                ORDER BY updated_at DESC LIMIT 1
            """, (plan_id,)).fetchone()
            return _decode_task(row) if row else None

    def list_all_tasks(self) -> list[dict]:
        with connect(self.db_path) as db:
            return [_decode_task(row) for row in db.execute("SELECT * FROM trip_tasks")]

    def mark_unfinished_tasks_failed(self, reason: str) -> int:
        with connect(self.db_path) as db:
            return db.execute("""
                UPDATE trip_tasks SET status='failed', stage='failed', progress=100,
                    message=?, error=?, updated_at=?
                WHERE status NOT IN ('completed', 'failed', 'waiting')
            """, (reason, reason, datetime.now().isoformat())).rowcount

    def list_history_items(self, limit: int = 10) -> list[dict]:
        items = []
        with connect(self.db_path) as db:
            rows = db.execute("""
                SELECT * FROM trip_tasks WHERE status='completed' AND is_preview=0
                ORDER BY updated_at DESC
            """)
            for row in rows:
                if len(items) >= limit:
                    break
                item = _history_item(_decode_task(row))
                if item:
                    items.append(item)
        return items

    def save_revision(self, plan_id: str, revision: int, plan_dict: dict,
                      graph_dict: dict | None = None, change_summary: str = "") -> None:
        with connect(self.db_path) as db:
            _insert_revision(db, plan_id, revision, plan_dict, graph_dict,
                             change_summary, datetime.now().isoformat())

    def list_revisions(self, plan_id: str) -> list[dict]:
        with connect(self.db_path) as db:
            rows = db.execute("""
                SELECT plan_id, revision, change_summary, created_at
                FROM trip_revisions WHERE plan_id=? ORDER BY revision DESC
            """, (plan_id,))
            return [dict(row) for row in rows]

    def get_revision(self, plan_id: str, revision: int) -> dict | None:
        with connect(self.db_path) as db:
            row = db.execute("""
                SELECT plan_id, revision, change_summary, created_at, plan_json, graph_json
                FROM trip_revisions WHERE plan_id=? AND revision=?
            """, (plan_id, revision)).fetchone()
        if not row:
            return None
        snapshot = dict(row)
        snapshot["plan"] = json.loads(snapshot.pop("plan_json"))
        graph = snapshot.pop("graph_json")
        snapshot["graph_data"] = json.loads(graph) if graph is not None else None
        return snapshot

    def migrate_legacy_json_dir(self, legacy_dir: Path) -> int:
        """Keep the original files and their modification times. Never overwrite SQLite edits."""
        imported = 0
        with connect(self.db_path) as db:
            for path in sorted(legacy_dir.glob("*.json")):
                try:
                    task = json.loads(path.read_text(encoding="utf-8-sig"))
                    if not isinstance(task, dict):
                        continue
                    task["task_id"] = str(task.get("task_id") or path.stem)
                    modified = datetime.fromtimestamp(path.stat().st_mtime)
                    task["updated_at"] = task.get("updated_at") or modified.isoformat()
                    datetime.fromisoformat(task["updated_at"])
                    task.setdefault("created_at", task["updated_at"])
                    task.setdefault("status", "failed")
                    task.setdefault("stage", task["status"])
                    task.setdefault("progress", 100)
                    result = task.get("result") or {}
                    if not isinstance(result, dict) or not isinstance(task.get("request_payload") or {}, dict):
                        raise ValueError("Invalid task payload")
                    if result.get("data") is not None and not isinstance(result["data"], dict):
                        raise ValueError("Invalid plan")
                    values = _task_values(task)
                    inserted = db.execute(_INSERT_TASK + " ON CONFLICT(task_id) DO NOTHING", values)
                except (OSError, ValueError, TypeError, sqlite3.IntegrityError, sqlite3.ProgrammingError) as exc:
                    logger.warning("跳过无法读取的历史任务 {}: {}", path.name, exc)
                    continue

                if not inserted.rowcount:
                    continue
                if values["status"] == "completed" and not values["is_preview"] and result.get("data") is not None:
                    _insert_revision(db, values["plan_id"], 1, result["data"],
                                     result.get("graph_data"), "", values["updated_at"], seed=True)
                imported += 1
        return imported

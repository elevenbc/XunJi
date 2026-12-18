"""SQLite schema and connection settings shared by backend services."""

import os
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path


DATA_DIR = Path(__file__).resolve().parents[2] / "data"


def get_default_db_path() -> Path:
    return Path(os.environ.get("APP_DB_PATH") or DATA_DIR / "app.db")


@contextmanager
def connect(db_path: Path | str) -> Iterator[sqlite3.Connection]:
    """Commit on success, roll back on error, and always release the file."""
    with closing(sqlite3.connect(db_path)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        with db:
            yield db


def initialize_database(db_path: Path | str) -> None:
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    with connect(db_path) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript("""
            CREATE TABLE IF NOT EXISTS schema_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS trip_tasks (
                task_id TEXT PRIMARY KEY,
                plan_id TEXT NOT NULL,
                status TEXT NOT NULL,
                stage TEXT NOT NULL,
                progress INTEGER NOT NULL,
                message TEXT NOT NULL,
                result_json TEXT,
                error TEXT,
                request_payload_json TEXT,
                is_preview INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS trip_history ON trip_tasks(updated_at DESC)
                WHERE status='completed' AND is_preview=0;
            CREATE TABLE IF NOT EXISTS trip_revisions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                plan_id TEXT NOT NULL,
                revision INTEGER NOT NULL,
                plan_json TEXT NOT NULL,
                graph_json TEXT,
                change_summary TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                UNIQUE(plan_id, revision)
            );
            CREATE TABLE IF NOT EXISTS user_memory (
                user_id TEXT,
                memory_id TEXT PRIMARY KEY,
                content TEXT,
                source TEXT,
                weight REAL,
                create_time REAL,
                last_access_time REAL
            );
        """)

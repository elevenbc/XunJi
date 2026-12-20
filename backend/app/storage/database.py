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
def connect(db_path: Path | str, *, read_only: bool = False) -> Iterator[sqlite3.Connection]:
    """Commit on success, roll back on error, and always release the file."""
    target = Path(db_path).resolve().as_uri() + "?mode=ro" if read_only else db_path
    with closing(sqlite3.connect(target, uri=read_only)) as db:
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
            CREATE TABLE IF NOT EXISTS trip_repair_proofs (
                plan_id TEXT NOT NULL,
                revision INTEGER NOT NULL,
                digest TEXT NOT NULL,
                PRIMARY KEY(plan_id, revision, digest),
                FOREIGN KEY(plan_id, revision) REFERENCES trip_revisions(plan_id, revision) ON DELETE CASCADE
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
            CREATE TABLE IF NOT EXISTS knowledge_notes (
                note_id TEXT PRIMARY KEY,
                city TEXT NOT NULL,
                source_kind TEXT NOT NULL,
                title TEXT NOT NULL,
                url TEXT NOT NULL DEFAULT '',
                raw_text TEXT NOT NULL,
                keywords TEXT NOT NULL DEFAULT '',
                fetched_at TEXT NOT NULL,
                expires_at TEXT
            );
            CREATE INDEX IF NOT EXISTS knowledge_notes_city ON knowledge_notes(city);
            CREATE TABLE IF NOT EXISTS knowledge_pois (
                poi_key TEXT PRIMARY KEY,
                city TEXT NOT NULL,
                name TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT '景点',
                zone TEXT NOT NULL DEFAULT '',
                address TEXT NOT NULL DEFAULT '',
                longitude REAL,
                latitude REAL,
                recommended_duration INTEGER NOT NULL DEFAULT 120,
                summary TEXT NOT NULL DEFAULT '',
                pitfalls TEXT NOT NULL DEFAULT '',
                reservation_required INTEGER NOT NULL DEFAULT 0,
                reservation_tips TEXT NOT NULL DEFAULT '',
                tags_json TEXT NOT NULL DEFAULT '[]',
                sources_json TEXT NOT NULL DEFAULT '[]',
                mention_count INTEGER NOT NULL DEFAULT 1,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS knowledge_pois_city ON knowledge_pois(city);
            CREATE TABLE IF NOT EXISTS knowledge_edges (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                city TEXT NOT NULL,
                source_poi_key TEXT NOT NULL,
                target_poi_key TEXT NOT NULL,
                relation TEXT NOT NULL,
                weight REAL NOT NULL DEFAULT 1.0,
                evidence_note_id TEXT NOT NULL DEFAULT '',
                metadata_json TEXT NOT NULL DEFAULT '{}',
                updated_at TEXT NOT NULL,
                UNIQUE(city, source_poi_key, target_poi_key, relation)
            );
            CREATE INDEX IF NOT EXISTS knowledge_edges_city ON knowledge_edges(city);
            CREATE TABLE IF NOT EXISTS xhs_search_cache (
                cache_key TEXT PRIMARY KEY,
                city TEXT NOT NULL,
                keywords TEXT NOT NULL,
                response_text TEXT NOT NULL,
                evidence_json TEXT NOT NULL,
                fetched_at TEXT NOT NULL,
                expires_at TEXT NOT NULL
            );
        """)

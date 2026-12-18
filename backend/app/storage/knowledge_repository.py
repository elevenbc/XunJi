"""SQLite persistence for travel notes, POIs, relationships and search results."""

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .database import connect, get_default_db_path, initialize_database


def normalize_city(city: str) -> str:
    return city.rsplit("-", 1)[-1].strip().removesuffix("市").strip()


def make_poi_key(city: str, name: str) -> str:
    return f"{normalize_city(city)}:{name.strip()}"


def merge_sources(existing: list[dict], incoming: list[dict]) -> list[dict]:
    sources = {}
    for source in existing + incoming:
        identity = tuple(source.get(k, "") for k in ("kind", "url", "title"))
        sources[identity] = source
    return list(sources.values())


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False)


def _decode(row: sqlite3.Row) -> dict:
    result = {}
    for key in row.keys():
        if key.endswith("_json"):
            result[key[:-5]] = json.loads(row[key])
        elif key == "reservation_required":
            result[key] = bool(row[key])
        else:
            result[key] = row[key]
    return result


def _save_note(db, note: dict) -> str:
    db.execute("""
        INSERT INTO knowledge_notes
            (note_id, city, source_kind, title, url, raw_text, keywords, fetched_at, expires_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(note_id) DO UPDATE SET
            city=excluded.city, source_kind=excluded.source_kind, title=excluded.title,
            url=excluded.url, raw_text=excluded.raw_text, keywords=excluded.keywords,
            fetched_at=excluded.fetched_at, expires_at=excluded.expires_at
    """, (note["note_id"], normalize_city(note["city"]), note.get("source_kind", "xhs"),
          note.get("title", ""), note.get("url", ""), note.get("raw_text", note.get("text", "")),
          note.get("keywords", ""), note.get("fetched_at") or datetime.now(timezone.utc).isoformat(),
          note.get("expires_at")))
    return note["note_id"]


def _save_poi(db, poi: dict) -> dict:
    city, name = normalize_city(poi["city"]), poi["name"].strip()
    key = poi.get("poi_key") or make_poi_key(city, name)
    row = db.execute("SELECT * FROM knowledge_pois WHERE poi_key=?", (key,)).fetchone()
    old = _decode(row) if row else {}
    tags = dict.fromkeys(old.get("tags", []) + (poi.get("tags") or []))
    sources = merge_sources(old.get("sources", []), poi.get("sources") or [])

    values = {"poi_key": key, "city": city, "name": name,
              "tags_json": _json(list(tags)), "sources_json": _json(sources),
              "reservation_required": bool(old.get("reservation_required") or poi.get("reservation_required")),
              "recommended_duration": poi.get("recommended_duration") or poi.get("duration")
                                      or old.get("recommended_duration", 120),
              "mention_count": old.get("mention_count", 0) + 1,
              "updated_at": datetime.now(timezone.utc).isoformat()}
    for field in ("category", "zone", "address", "summary", "pitfalls", "reservation_tips"):
        values[field] = (poi.get(field) or "").strip() or old.get(field, "景点" if field == "category" else "")
    for field in ("longitude", "latitude"):
        coord = poi.get(field, (poi.get("location") or {}).get(field))
        values[field] = old.get(field) if coord in (None, "") else coord

    # Column names come exclusively from the fixed fields above.
    columns = ", ".join(values)
    params = ", ".join(f":{k}" for k in values)
    updates = ", ".join(f"{k}=excluded.{k}" for k in values if k != "poi_key")
    saved = db.execute(f"""
        INSERT INTO knowledge_pois ({columns}) VALUES ({params})
        ON CONFLICT(poi_key) DO UPDATE SET {updates} RETURNING *
    """, values).fetchone()
    return _decode(saved)


def _save_edge(db, city, source, target, relation, weight_delta, evidence_note_id, metadata):
    if relation in {"PAIRED_WITH", "NEAR_BY"}:
        source, target = sorted((source, target))
    db.execute("""
        INSERT INTO knowledge_edges
            (city, source_poi_key, target_poi_key, relation, weight, evidence_note_id, metadata_json, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(city, source_poi_key, target_poi_key, relation) DO UPDATE SET
            weight=weight + excluded.weight, updated_at=excluded.updated_at,
            evidence_note_id=COALESCE(NULLIF(excluded.evidence_note_id, ''), evidence_note_id),
            metadata_json=COALESCE(NULLIF(excluded.metadata_json, '{}'), metadata_json)
    """, (normalize_city(city), source, target, relation, weight_delta, evidence_note_id,
          _json(metadata or {}), datetime.now(timezone.utc).isoformat()))


class KnowledgeRepository:
    def __init__(self, db_path: Path | str | None = None, *, read_only: bool = False):
        self.db_path = Path(db_path) if db_path is not None else get_default_db_path()
        self._read_only = read_only
        if not read_only:
            initialize_database(self.db_path)

    def _connect(self):
        return connect(self.db_path, read_only=self._read_only)

    def upsert_note(self, note: dict) -> str:
        with self._connect() as db:
            return _save_note(db, note)

    def has_note(self, note_id: str) -> bool:
        with self._connect() as db:
            return db.execute("SELECT 1 FROM knowledge_notes WHERE note_id=?", (note_id,)).fetchone() is not None

    def list_notes(self, city: str, limit: int = 50) -> list[dict]:
        with self._connect() as db:
            return [dict(row) for row in db.execute(
                "SELECT * FROM knowledge_notes WHERE city=? ORDER BY fetched_at DESC LIMIT ?",
                (normalize_city(city), limit))]

    def upsert_poi(self, poi: dict) -> dict:
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")  # Serialize the read/merge/write across concurrent collectors.
            return _save_poi(db, poi)

    def list_pois(self, city: str, *, category: str | None = None, tag: str | None = None,
                  limit: int = 100) -> list[dict]:
        sql = "SELECT * FROM knowledge_pois WHERE city=?"
        args = [normalize_city(city)]
        if category:
            sql += " AND category=?"
            args.append(category)
        if tag:
            sql += " AND EXISTS (SELECT 1 FROM json_each(tags_json) WHERE value=?)"
            args.append(tag)
        sql += " ORDER BY mention_count DESC, updated_at DESC LIMIT ?"
        with self._connect() as db:
            return [_decode(row) for row in db.execute(sql, (*args, limit))]

    def delete_poi(self, poi_key: str) -> bool:
        with self._connect() as db:
            row = db.execute("DELETE FROM knowledge_pois WHERE poi_key=? RETURNING city", (poi_key,)).fetchone()
            if not row:
                return False
            db.execute("DELETE FROM knowledge_edges WHERE source_poi_key=? OR target_poi_key=?", (poi_key, poi_key))
            # Cached candidate text may still mention the deleted POI.
            db.execute("DELETE FROM xhs_search_cache WHERE city=?", (row["city"],))
            return True

    def upsert_edge(self, city: str, source_poi_key: str, target_poi_key: str, relation: str, *,
                    weight_delta: float = 1.0, evidence_note_id: str = "", metadata: dict | None = None) -> None:
        with self._connect() as db:
            _save_edge(db, city, source_poi_key, target_poi_key, relation, weight_delta, evidence_note_id, metadata)

    def list_edges(self, city: str, relation: str | None = None) -> list[dict]:
        sql = "SELECT * FROM knowledge_edges WHERE city=?"
        args = [normalize_city(city)]
        if relation:
            sql += " AND relation=?"
            args.append(relation)
        with self._connect() as db:
            return [_decode(row) for row in db.execute(sql + " ORDER BY weight DESC, id", args)]

    def save_ingestion(self, city: str, notes: list[dict], pois: list[dict],
                       pairs: list[tuple[str, str, str]]) -> list[dict] | None:
        """Commit a whole extraction, or skip a concurrent duplicate guide import."""
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if len(notes) == 1 and notes[0]["source_kind"] == "user_import":
                if db.execute("SELECT 1 FROM knowledge_notes WHERE note_id=?", (notes[0]["note_id"],)).fetchone():
                    return None
            for note in notes:
                _save_note(db, note)
            saved = [_save_poi(db, poi) for poi in pois]
            for a, b, note_id in pairs:
                _save_edge(db, city, make_poi_key(city, a), make_poi_key(city, b),
                           "PAIRED_WITH", 1.0, note_id, None)
            return saved

    def invalidate_search_cache(self, city: str) -> None:
        with self._connect() as db:
            db.execute("DELETE FROM xhs_search_cache WHERE city=?", (normalize_city(city),))

    def list_cities_summary(self) -> list[dict]:
        with self._connect() as db:
            return [dict(row) for row in db.execute("""
                SELECT city, SUM(p) AS poi_count, SUM(n) AS note_count, SUM(e) AS edge_count,
                       MAX(latest) AS last_updated
                FROM (
                    SELECT city, COUNT(*) p, 0 n, 0 e, MAX(updated_at) latest FROM knowledge_pois GROUP BY city
                    UNION ALL
                    SELECT city, 0, COUNT(*), 0, MAX(fetched_at) FROM knowledge_notes GROUP BY city
                    UNION ALL
                    SELECT city, 0, 0, COUNT(*), MAX(updated_at) FROM knowledge_edges GROUP BY city
                ) GROUP BY city ORDER BY last_updated DESC, city
            """)]

    def get_search_cache(self, city: str, keywords: str, *, now: datetime | None = None) -> dict | None:
        key = _json([normalize_city(city), keywords.strip()])
        with self._connect() as db:
            row = db.execute("SELECT * FROM xhs_search_cache WHERE cache_key=?", (key,)).fetchone()
        now = now or datetime.now(timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        if not row or datetime.fromisoformat(row["expires_at"]) <= now:
            return None
        return _decode(row)

    def set_search_cache(self, city: str, keywords: str, response_text: str, evidence: dict, *,
                         ttl_days: int = 14) -> None:
        city, keywords = normalize_city(city), keywords.strip()
        now = datetime.now(timezone.utc)
        with self._connect() as db:
            db.execute("""
                INSERT INTO xhs_search_cache
                    (cache_key, city, keywords, response_text, evidence_json, fetched_at, expires_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET response_text=excluded.response_text,
                    evidence_json=excluded.evidence_json, fetched_at=excluded.fetched_at, expires_at=excluded.expires_at
            """, (_json([city, keywords]), city, keywords, response_text, _json(evidence),
                  now.isoformat(), (now + timedelta(days=ttl_days)).isoformat()))

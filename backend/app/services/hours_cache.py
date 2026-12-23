"""Short-lived local cache of public map POI details, independent of user itinerary data."""
import json
import sqlite3
import time
from datetime import datetime, timedelta, timezone

from ..storage.database import connect, get_default_db_path

CN = timezone(timedelta(hours=8))


class HoursCache:
    def __init__(self, path=None):
        self.path = path or get_default_db_path().with_suffix(".hours.sqlite3")

    def get(self, poi_id):
        if not self.path.is_file():
            return None
        try:
            with connect(self.path, read_only=True) as db:
                row = db.execute("SELECT fetched, payload FROM hours WHERE poi_id=?", (poi_id,)).fetchone()
            now = time.time()
            if not row or not 0 <= now - row[0] < 86400:
                return None
            poi = json.loads(row[1])
            if not isinstance(poi, dict) or poi.get("id") != poi_id:
                return None
            poi["_hours_fetched"] = datetime.fromtimestamp(row[0], CN).isoformat(timespec="seconds")
            return poi
        except (OSError, sqlite3.Error, ValueError, TypeError):
            return None

    def put(self, poi):
        business = poi.get("business")
        if not poi.get("id") or not isinstance(business, dict) or not business.get("opentime_week"):
            return
        data = {key: poi.get(key) for key in ("id", "name", "type", "typecode", "location", "cityname")}
        data["business"] = {k: business.get(k) for k in ("opentime_week", "opentime_today")}
        try:
            with connect(self.path) as db:
                db.execute("CREATE TABLE IF NOT EXISTS hours(poi_id TEXT PRIMARY KEY, fetched REAL, payload TEXT)")
                now = time.time()
                db.execute("DELETE FROM hours WHERE fetched < ?", (now - 86400,))
                db.execute("INSERT OR REPLACE INTO hours VALUES(?,?,?)", (poi["id"], now, json.dumps(data)))
        except (OSError, sqlite3.Error, TypeError):
            pass

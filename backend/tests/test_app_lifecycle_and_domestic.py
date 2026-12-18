import ast
import json
import os
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
from loguru import logger

from app import config
from app.api import main
from app.api.routes import settings, trip
from app.models.schemas import Location
from app.services import map_dispatcher
from app.services.task_manager import TripTaskManager
from app.storage.trip_repository import TripRepository
from test_domestic_planning import temporary_storage


class AppLifecycleTests(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(temporary_storage())
        db = root / "app.db"
        self.enterContext(patch.dict(os.environ, APP_DB_PATH=str(db)))
        self.runtime = root / "runtime_settings.json"
        self.enterContext(patch.multiple(
            config, _RUNTIME_SETTINGS_FILE=self.runtime, _runtime_overrides={},
            settings=config.settings.model_copy(deep=True),
        ))
        self.manager = Mock(wraps=TripTaskManager(TripRepository(db)))
        self.enterContext(patch.object(trip, "task_manager", self.manager))

    def test_lifespan_and_request_ids(self):
        records = []
        sink = logger.add(lambda msg: records.append(msg.record))
        self.addCleanup(logger.remove, sink)
        with TestClient(main.app) as client:
            response = client.get("/health")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["status"], "healthy")
            request_id = response.headers["X-Request-ID"]
            self.assertRegex(request_id, r"^[0-9a-f]{8,16}$")
            self.assertTrue(any(
                record["extra"].get("request_id") == request_id
                and record["message"].startswith("GET /health -> 200 (")
                for record in records
            ))
            missing = client.get("/api/missing", headers={"X-Request-ID": "client-123"})
            self.assertEqual(missing.status_code, 404)
            self.assertEqual(missing.headers["X-Request-ID"], "client-123")
        self.manager.bootstrap.assert_called_once_with()

    def test_unhandled_error_preserves_request_id(self):
        with TestClient(main.app, raise_server_exceptions=False) as client:
            with patch.object(settings, "get_runtime_settings", side_effect=RuntimeError("offline")):
                response = client.get("/api/settings", headers={"X-Request-ID": "client-500"})
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.headers["X-Request-ID"], "client-500")

    def test_settings_accept_legacy_fields(self):
        resets = [self.enterContext(patch.object(settings, name, wraps=getattr(settings, name)))
                  for name in ("reset_llm", "reset_amap_service", "reset_trip_planner_agent")]
        payload = {"google_maps_api_key": "legacy", "google_maps_proxy": "unused"}
        with TestClient(main.app) as client:
            response = client.put("/api/settings", json=payload)
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.json()["success"])
            self.assertEqual(json.loads(self.runtime.read_text(encoding="utf-8")), payload)
            for key, value in payload.items():
                self.assertEqual(response.json()["data"][key], value)
            self.assertEqual(map_dispatcher.get_map_provider(), "amap")
        for reset in resets:
            reset.assert_called_once_with()


class DomesticMapTests(unittest.TestCase):
    @patch("app.services.map_dispatcher.get_amap_service")
    def test_direct_geocoding(self, get_service):
        self.assertEqual(map_dispatcher.get_map_provider(), "amap")
        geocode = get_service.return_value.geocode
        geocode.return_value = Location(longitude=116.4, latitude=39.9)
        result = map_dispatcher.geocode_unified("故宫", "北京", address_en="Palace")
        geocode.assert_called_once_with("故宫", "北京")
        self.assertEqual(result, {"longitude": 116.4, "latitude": 39.9})
        geocode.return_value = None
        self.assertIsNone(map_dispatcher.geocode_unified("未知"))
        geocode.assert_called_with("未知", None)

    def test_no_google_map_service_imports(self):
        for path in (Path(__file__).resolve().parents[1] / "app").rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_bytes(), filename=str(path))):
                if isinstance(node, (ast.Import, ast.ImportFrom)):
                    names = [alias.name for alias in node.names]
                    if isinstance(node, ast.ImportFrom) and node.module:
                        names.append(node.module)
                    for name in names:
                        self.assertNotIn("google_map_service", name.split("."), f"{path}:{node.lineno}")

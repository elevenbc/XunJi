"""Offline tests for shared storage, recovery, revision history and event delivery."""

import asyncio
import json
import os
import sqlite3
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routes import trip
from app.memory.data_model import MemoryItem
from app.memory.sqlite_store import SqliteMemoryStore
from app.models.schemas import TripPlanResponse
from app.services.task_manager import TripTaskManager
from app.storage.database import connect, get_default_db_path
from app.storage.trip_repository import TripRepository
from test_domestic_planning import plan, temporary_storage


class RepositoryTests(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(temporary_storage())
        self.path = self.root / "data" / "app.db"
        self.repo = TripRepository(self.path)

    def test_schema_task_round_trip_and_recovery(self):
        with connect(self.path) as db:
            self.assertEqual(db.execute("PRAGMA journal_mode").fetchone()[0], "wal")
            self.assertEqual(db.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertTrue({"schema_meta", "trip_tasks", "trip_revisions", "user_memory"} <= tables)

        self.assertIsNone(self.repo.get_task("missing"))
        self.repo.upsert_task({"task_id": "a", "request_payload": {"city": "杭州"}})
        first = self.repo.get_task("a")
        self.repo.upsert_task({**first, "progress": 45, "status": "running"})
        self.repo.upsert_task({"task_id": "b", "status": "queued"})
        self.repo.upsert_task({"task_id": "c", "status": "failed", "error": "original"})
        self.repo.upsert_task({"task_id": "d", "status": "completed", "result": {"data": {}}})
        reopened = TripRepository(str(self.path))
        self.assertEqual(len(reopened.list_all_tasks()), 4)
        self.assertEqual(reopened.get_task("a")["progress"], 45)
        self.assertEqual(reopened.mark_unfinished_tasks_failed("restart"), 2)
        self.assertEqual(reopened.mark_unfinished_tasks_failed("again"), 0)
        failed = reopened.get_task("a")
        self.assertEqual(failed["created_at"], first["created_at"])
        self.assertEqual(failed["request_payload"], {"city": "杭州"})
        self.assertEqual((failed["status"], failed["stage"], failed["progress"]), ("failed", "failed", 100))
        self.assertEqual((failed["error"], failed["message"]), ("restart", "restart"))
        self.assertEqual(reopened.get_task("c")["error"], "original")
        self.assertEqual(reopened.get_task("d")["status"], "completed")

    def test_migration_is_idempotent_preserves_files_and_history(self):
        legacy = self.root / "trip_tasks"
        legacy.mkdir()
        data = plan().model_dump(mode="json")
        data["cities"] = ["北京", "西安"]
        graph = {"nodes": [], "edges": []}
        original = {"status": "completed", "result": {"data": data, "graph_data": graph}}
        source = legacy / "abcd1234.json"
        source.write_text(json.dumps(original, ensure_ascii=False), encoding="utf-8")
        before = source.read_bytes()
        (legacy / "preview.json").write_text(json.dumps({**original, "is_preview": True}), encoding="utf-8")
        (legacy / "bad.json").write_text("{", encoding="utf-8")
        (legacy / "old.json").write_text(json.dumps({
            "task_id": "older", "status": "completed", "updated_at": "2000-01-01T00:00:00",
            "request_payload": {"city": "重庆", "travel_days": 3}, "result": {"message": "旧行程"},
        }), encoding="utf-8")

        self.assertEqual(self.repo.migrate_legacy_json_dir(legacy), 3)
        history = self.repo.list_history_items()
        self.assertEqual([item["task_id"] for item in history], ["abcd1234", "older"])
        self.assertEqual(self.repo.list_history_items(1), history[:1])
        self.assertEqual(history[0], {
            "task_id": "abcd1234", "plan_id": "abcd1234", "city": "北京 → 西安",
            "cities": ["北京", "西安"], "start_date": data["start_date"], "end_date": data["end_date"],
            "travel_days": 2, "updated_at": datetime.fromtimestamp(source.stat().st_mtime).isoformat(timespec="seconds"),
            "overall_suggestions": "测试",
        })
        self.assertEqual(history[1]["city"], "重庆")
        self.assertEqual(history[1]["overall_suggestions"], "旧行程")
        self.assertEqual(self.repo.list_revisions("preview"), [])
        snapshot = self.repo.get_revision("abcd1234", 1)
        self.assertEqual((snapshot["plan"], snapshot["graph_data"]), (data, graph))
        manager = TripTaskManager(self.repo)
        manager.save_plan_revision("abcd1234", {"revision": 2, "data": {**data, "city": "新行程"}})
        self.assertEqual(self.repo.migrate_legacy_json_dir(legacy), 0)
        self.assertEqual(self.repo.get_task("abcd1234")["result"]["revision"], 2)
        self.assertEqual([r["revision"] for r in self.repo.list_revisions("abcd1234")], [2, 1])
        self.assertEqual(source.read_bytes(), before)

    def test_distinct_plan_id_edits_the_saved_task_only(self):
        manager = TripTaskManager(self.repo)
        manager.create_task("main", plan_id="plan")
        manager.create_task("preview", plan_id="plan", is_preview=True)
        for task_id in ("main", "preview"):
            manager.update_task(task_id, status="completed", result={"data": {"city": "北京"}}, strict=True)
        manager.update_task("main", status="completed", message="done", strict=True)
        self.assertEqual(len(manager.list_revisions("plan")), 1)
        manager.save_plan_revision("plan", {"data": {"city": "上海"}})
        self.assertEqual(manager.get_task("main")["result"]["revision"], 2)
        self.assertEqual(manager.get_task("preview")["result"]["data"]["city"], "北京")
        self.assertEqual(manager.get_revision("plan", 2)["plan"]["city"], "上海")

    def test_duplicate_revision_cannot_replace_snapshot(self):
        self.repo.save_revision("plan", 1, {"city": "南京"}, change_summary="初始计划")
        with self.assertRaises(sqlite3.IntegrityError):
            self.repo.save_revision("plan", 1, {"city": "上海"})
        snapshot = self.repo.get_revision("plan", 1)
        self.assertIsNone(snapshot["graph_data"])
        self.assertEqual(snapshot["plan"], {"city": "南京"})
        self.assertEqual(snapshot["change_summary"], "初始计划")
        self.assertIsNone(self.repo.get_revision("other", 1))

    def test_startup_recovery_and_websocket_snapshot(self):
        legacy = self.path.parent / "trip_tasks"
        legacy.mkdir()
        (legacy / "1234abcd.json").write_text(json.dumps({
            "status": "processing", "request_payload": {"city": "北京"},
        }), encoding="utf-8")
        manager = TripTaskManager(self.repo)
        manager.bootstrap()
        app = FastAPI()
        app.include_router(trip.router, prefix="/api")
        with patch.object(trip, "task_manager", manager), TestClient(app) as client:
            recovered = self.repo.get_task("1234abcd")
            self.assertEqual(recovered["status"], "failed")
            self.assertIn("重启", recovered["error"])
            with patch.object(self.repo, "get_task", side_effect=AssertionError("expected preload")):
                with client.websocket_connect("/api/trip/ws/1234abcd") as ws:
                    self.assertEqual(ws.receive_json(), manager.build_event("1234abcd", recovered))
                    self.assertEqual(ws.receive()["type"], "websocket.close")
            with client.websocket_connect("/api/trip/ws/ffffffff") as ws:
                self.assertEqual(ws.receive_json()["status"], "failed")
                self.assertEqual(ws.receive()["code"], 1008)
            self.assertFalse(manager._subscribers)


class TaskApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = self.enterContext(temporary_storage())
        self.repo = TripRepository(directory / "app.db")
        self.manager = TripTaskManager(self.repo)
        self.enterContext(patch.object(trip, "task_manager", self.manager))
        self.enterContext(patch.object(trip, "DomesticMapClient"))
        app = FastAPI()
        app.include_router(trip.router, prefix="/api")
        self.client = await self.enterAsyncContext(
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test/api/trip/")
        )
        self.task_id = "abcd1234"
        self.manager.create_task(self.task_id, request_payload={"city": "北京"})
        self.original = TripPlanResponse(success=True, plan_id=self.task_id, data=plan())

    def complete(self):
        self.manager.update_task(self.task_id, status="completed", stage="completed", progress=100,
                                 result=self.original, strict=True, change_summary="生成行程")

    async def test_generation_and_put_expose_immutable_revisions(self):
        with patch.object(trip, "get_trip_planner_agent") as agent, \
             patch.object(trip, "check_plan", new=AsyncMock(return_value=plan())):
            agent.return_value.plan_trip = AsyncMock(return_value=plan())
            submitted = await self.client.post("plan", json={
                "city": "北京", "start_date": "2026-10-19", "end_date": "2026-10-20",
                "travel_days": 2, "transportation": "步行", "accommodation": "经济型",
            })
            self.assertEqual(submitted.status_code, 200, submitted.text)
            task_id = submitted.json()["task_id"]
            self.assertEqual(submitted.json()["ws_url"], f"/api/trip/ws/{task_id}")
            await asyncio.sleep(0)
        status = (await self.client.get(f"status/{task_id}")).json()
        self.assertEqual(status["status"], "completed")
        url = f"plans/{task_id}"
        draft = plan()
        draft.days[0].attractions[0].ticket_price = 13.5
        with patch.object(trip, "check_day", new=AsyncMock(return_value=draft.days[0])) as check:
            saved = await self.client.put(url, json={"plan": draft.model_dump(), "expected_revision": 1})
            check.assert_awaited_once()
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()["data"]["budget"]["total"], 263.5)
        revisions = (await self.client.get(f"{url}/revisions")).json()
        self.assertEqual(revisions["plan_id"], task_id)
        self.assertEqual([r["revision"] for r in revisions["items"]], [2, 1])
        self.assertEqual(revisions["items"][0]["change_summary"], "手动编辑保存")
        for item in revisions["items"]:
            self.assertEqual(set(item), {"plan_id", "revision", "created_at", "change_summary"})
        for expected in (status["result"], saved.json()):
            detail = await self.client.get(f"{url}/revisions/{expected['revision']}")
            self.assertEqual(detail.status_code, 200, detail.text)
            snapshot = TripPlanResponse.model_validate(detail.json()).model_dump(mode="json")
            for field in ("success", "revision", "plan_id", "data", "graph_data"):
                self.assertEqual(snapshot[field], expected[field])
        self.assertEqual((await self.client.get(f"{url}/revisions/99")).status_code, 404)

    async def test_check_day_preserves_saved_plan_and_revision(self):
        self.complete()
        checked = plan()
        checked.days[0].description = "仅检查"
        with patch.object(trip, "check_plan", new=AsyncMock(return_value=checked)) as check:
            response = await self.client.post(f"plans/{self.task_id}/check-day", json={
                "plan": self.original.data.model_dump(), "day_index": 0, "expected_revision": 1,
            })
        check.assert_awaited_once_with(self.original.data, 0)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["revision"], 1)
        self.assertEqual(response.json()["data"]["days"][0]["description"], "仅检查")
        self.assertEqual(self.repo.get_task(self.task_id)["result"], self.original.model_dump(mode="json"))
        self.assertEqual(len(self.manager.list_revisions(self.task_id)), 1)

    async def test_strict_progress_failure_keeps_previous_snapshot(self):
        listener = self.manager.subscribe(self.task_id)
        with patch.object(self.repo, "upsert_task", side_effect=OSError("write failed")):
            with self.assertRaises(OSError):
                self.manager.update_task(self.task_id, progress=60, strict=True)
        self.assertTrue(listener.empty())
        self.assertEqual(self.manager.get_task(self.task_id)["progress"], 0)
        response = await self.client.get(f"status/{self.task_id}")
        self.assertEqual(response.json(), {
            "task_id": self.task_id, "plan_id": self.task_id, "status": "processing",
            "stage": "submitted", "progress": 0, "progress_text": "任务已提交，等待执行...",
        })

    async def test_revision_insert_failure_rolls_back_task_and_publishes_nothing(self):
        self.complete()
        queue = self.manager.subscribe(self.task_id)
        before = self.repo.get_task(self.task_id)
        with connect(self.repo.db_path) as db:
            db.execute("""
                CREATE TRIGGER fail_snapshot BEFORE INSERT ON trip_revisions
                BEGIN SELECT RAISE(ABORT, 'snapshot error'); END
            """)
        response = await self.client.put(f"plans/{self.task_id}", json={
            "plan": self.original.data.model_dump(), "expected_revision": 1,
        })
        self.assertEqual(response.status_code, 500)
        self.assertEqual(self.manager.get_task(self.task_id), before)
        self.assertEqual(self.repo.get_task(self.task_id), before)
        self.assertEqual(len(self.repo.list_revisions(self.task_id)), 1)
        self.assertTrue(queue.empty())

    async def test_stale_cache_cannot_overwrite_another_managers_edit(self):
        self.complete()
        other = TripTaskManager(TripRepository(self.repo.db_path))
        other.save_plan_revision(self.task_id, self.original.model_copy(update={"revision": 2}))
        response = await self.client.put(f"plans/{self.task_id}", json={
            "plan": self.original.data.model_dump(), "expected_revision": 1,
        })
        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.manager.get_task(self.task_id)["result"]["revision"], 2)

    async def test_sse_terminal_snapshots_and_unknown_task(self):
        self.complete()
        self.manager.create_task("11112222", request_payload={"city": "上海"})
        self.manager.update_task("11112222", status="failed", stage="failed", error="失败", strict=True)
        for task_id in (self.task_id, "11112222"):
            response = await asyncio.wait_for(self.client.get(f"stream/{task_id}"), 3)
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.headers["content-type"].startswith("text/event-stream"))
            self.assertTrue(response.text.startswith("data: "))
            self.assertTrue(response.text.endswith("\n\n"))
            event = json.loads(response.text.removeprefix("data: "))
            self.assertEqual(event, self.manager.build_event(task_id, self.repo.get_task(task_id)))
            if event["status"] == "failed":
                self.assertEqual(event["request_payload"], {"city": "上海"})
            else:
                self.assertEqual(event["result"], self.original.model_dump(mode="json"))
        self.assertFalse(self.manager._subscribers)
        self.assertEqual((await self.client.get("stream/unknown")).status_code, 404)

    async def test_sse_live_updates_and_queue_isolation(self):
        listener = self.manager.subscribe(self.task_id)
        detached = self.manager.subscribe(self.task_id)
        self.manager.unsubscribe(self.task_id, detached)
        ready = asyncio.Event()
        subscribe = self.manager.subscribe

        def on_subscribe(task_id):
            queue = subscribe(task_id)
            ready.set()
            return queue

        async with asyncio.timeout(3):
            with patch.object(self.manager, "subscribe", side_effect=on_subscribe):
                response = asyncio.create_task(self.client.get(f"stream/{self.task_id}"))
                await ready.wait()
                self.manager.update_task(self.task_id, progress=50, stage="planning", strict=True)
                self.complete()
                body = (await response).text
        events = [json.loads(row.removeprefix("data: ")) for row in body.strip().split("\n\n")]
        self.assertEqual([e["progress"] for e in events], [0, 50, 100])
        self.assertEqual(events[-1]["status"], "completed")
        self.assertEqual([listener.get_nowait(), listener.get_nowait()], events[1:])
        self.assertTrue(detached.empty())
        self.manager.unsubscribe(self.task_id, listener)
        self.assertFalse(self.manager._subscribers)


class UnifiedMemoryTests(unittest.IsolatedAsyncioTestCase):
    async def test_shared_default_db_and_explicit_override(self):
        root = self.enterContext(temporary_storage())
        path = root / "shared" / "app.db"
        with patch.dict(os.environ, {"APP_DB_PATH": str(path)}):
            self.assertEqual(get_default_db_path(), path)
            store = SqliteMemoryStore()
            self.assertEqual(store.db_path, str(path))
            item = MemoryItem.create("喜欢历史建筑", "explicit", 8)
            await store.save("alice", item)
            repo = TripRepository()
            self.assertEqual(repo.db_path, path)
            repo.upsert_task({"task_id": "abcd1234", "status": "completed"})
            self.assertEqual(await SqliteMemoryStore().list_all("alice"), [item])
            self.assertEqual(await store.list_all("bob"), [])
            self.assertEqual(await SqliteMemoryStore(root / "separate.db").list_all("alice"), [])
            self.assertFalse(await store.delete("bob", item.memory_id))
            self.assertTrue(await store.delete("alice", item.memory_id))
            await store.save("alice", item)
            await store.clear("alice")
            self.assertEqual(await store.list_all("alice"), [])
            self.assertEqual(repo.get_task("abcd1234")["status"], "completed")

    def test_default_path_is_independent_of_working_directory(self):
        with patch.dict(os.environ):
            os.environ.pop("APP_DB_PATH", None)
            self.assertEqual(get_default_db_path(), Path(__file__).resolve().parents[1] / "data" / "app.db")

"""Offline copilot, knowledge grounding and FastAPI contract tests."""

import asyncio
import json
import os
import sqlite3
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import config
from app.api.routes import chat
from app.planner.route_optimizer import compute_plan_distance_km
from app.services import chat_service, copilot_service
from app.services.copilot_service import apply_copilot_actions, run_copilot
from app.services.domestic_trip_service import recalculate_budget
from app.services.llm_service import LLMResponse
from app.storage.database import DATA_DIR
from app.storage.knowledge_repository import KnowledgeRepository
from test_domestic_planning import attraction, plan, temporary_storage


SOURCE = {"kind": "note", "title": "北京攻略", "url": "https://example.org/guide", "fetched_at": "2026-01-01"}
POI = {"city": "北京市", "name": "景山公园", "longitude": 116.39, "latitude": 39.92, "zone": "西城",
       "summary": "登高看故宫", "tags": ["日落"], "recommended_duration": 75, "reservation_required": True,
       "reservation_tips": "提前一天预约", "sources": [SOURCE]}
REPLACE = {"type": "replace_attraction_from_kb", "day_index": 0, "target": 0, "replacement_name": " 景山 公园 "}
LOCK = {"type": "lock_attraction", "day_index": 0, "target": "故宫", "locked": True}
REMOVE = {"type": "remove_attraction", "day_index": 0, "target": 0}
UPDATE = {"type": "update_attraction", "day_index": 0, "target": "故宫"}
START = {"type": "update_day_start_time", "day_index": 0, "start_time": "08:15"}


def draft():
    result = plan()
    day = result.days[0]
    day.schedule_stale = False
    day.attractions = [attraction(name, ticket_price=20, estimated_arrival="09:30", travel_minutes=15)
                       for name in ["故宫", "颐和园", "北海"]]
    for stop, lon in zip(day.attractions, (116.4, 116.2, 116.38)):
        stop.location.longitude = lon
    recalculate_budget(result)
    return result


class CopilotActionsTests(unittest.TestCase):
    def setUp(self):
        self.plan = draft()

    def test_lock_guards_unlock_and_remove_without_mutating_input(self):
        original = self.plan.model_dump()
        result, diff, rejected = apply_copilot_actions(self.plan, [LOCK, REMOVE, REPLACE])
        self.assertEqual(self.plan.model_dump(), original)
        self.assertTrue(result.days[0].attractions[0].locked)
        self.assertEqual([item.action for item in diff.changes], ["lock_attraction"])
        self.assertIn("景点已锁定，请先解锁后再删除", rejected[0])
        self.assertIn("景点已锁定，请先解锁后再替换", rejected[1])
        result, diff, rejected = apply_copilot_actions(result, [{**LOCK, "locked": False}, REMOVE])
        self.assertFalse(rejected)
        self.assertEqual([a.name for a in result.days[0].attractions], ["颐和园", "北海"])
        self.assertEqual(diff.budget_delta, -20)
        self.assertTrue(result.days[0].schedule_stale)
        self.assertIsNone(result.days[0].attractions[0].travel_minutes)

    def test_last_stop_protected(self):
        result, diff, rejected = apply_copilot_actions(self.plan, [{**REMOVE, "day_index": 1}])
        self.assertIsNone(diff)
        self.assertIn("每天至少保留 1 个景点", rejected[0])
        self.assertEqual(result, self.plan)
        self.assertIsNot(result.days[0].attractions[0], self.plan.days[0].attractions[0])

    def test_reorder_pins_locked_slots_and_requires_complete_permutation(self):
        self.plan.days[0].attractions[1].locked = True
        actions = [{"type": "reorder_day", "day_index": 0, "order": order} for order in
                   [["北海"], ["北海", "颐和园", "故宫"], ["北海", "北海"], ["北海", "故宫"]]]
        result, diff, rejected = apply_copilot_actions(self.plan, actions)
        self.assertEqual(len(rejected), 3)
        self.assertEqual([a.name for a in result.days[0].attractions], ["北海", "颐和园", "故宫"])
        self.assertTrue(result.days[0].attractions[1].locked)
        self.assertEqual(diff.changes[0].after, "北海 → 颐和园 → 故宫")

    def test_update_fields_budget_and_start_time(self):
        result, diff, rejected = apply_copilot_actions(
            self.plan, [{**UPDATE, "visit_duration": 65, "ticket_price": 36.55}, START])
        self.assertFalse(rejected)
        day = result.days[0]
        self.assertEqual(day.start_time, "08:15")
        self.assertTrue(day.schedule_stale)
        self.assertIsNone(day.attractions[0].estimated_arrival)
        self.assertEqual(day.attractions[0].visit_duration, 65)
        self.assertEqual(day.attractions[0].ticket_price_source, "manual")
        self.assertEqual((diff.budget_before, diff.budget_after, diff.budget_delta), (310, 326.55, 16.55))
        self.assertEqual(diff.changes[1].before, "09:00")
        self.assertEqual(diff.distance_after_km, diff.distance_before_km)

    def test_invalid_or_invented_fields_are_rejected_atomically(self):
        actions = [
            {**UPDATE, "visit_duration": 60, "ticket_price": -1}, {**UPDATE, "ticket_price": float("nan")},
            {**UPDATE, "ticket_price": True}, {**UPDATE, "visit_duration": 0}, {**UPDATE, "visit_duration": 1441},
            {**UPDATE, "visit_duration": "60"}, UPDATE, {**LOCK, "day_index": -1}, {**LOCK, "day_index": 2},
            {**LOCK, "target": False}, {**LOCK, "locked": "false"}, {**REMOVE, "target": -1},
            {**REMOVE, "target": 3}, {**REMOVE, "target": "故"}, {"type": "write_plan"}, None,
            {**START, "start_time": "24:00"}, {**START, "start_time": "8:00"}, {**START, "start_time": "12:60"},
            {**REPLACE, "location": {"longitude": 116, "latitude": 39}, "url": "https://fake.invalid"},
        ]
        result, diff, rejected = apply_copilot_actions(self.plan, actions)
        self.assertEqual(len(rejected), len(actions))
        self.assertIsNone(diff)
        self.assertEqual(result, self.plan)

    def test_no_change_including_cancelled_operations(self):
        self.plan.budget = None
        result, diff, rejected = apply_copilot_actions(self.plan, [
            LOCK, {**LOCK, "locked": False}, {**UPDATE, "ticket_price": 20}, {**START, "start_time": "09:00"},
        ])
        self.assertIsNone(diff)
        self.assertFalse(rejected)
        self.assertEqual(result, self.plan)

    def test_optimize_one_day_and_whole_trip(self):
        for args in ({"day_index": 0}, {}, {"day_index": None}):
            with self.subTest(args=args):
                result, diff, rejected = apply_copilot_actions(self.plan, [{"type": "optimize_route", **args}])
                self.assertFalse(rejected)
                self.assertEqual(diff.distance_before_km, compute_plan_distance_km(self.plan))
                self.assertEqual(diff.distance_after_km, compute_plan_distance_km(result))
                self.assertLess(diff.distance_after_km, diff.distance_before_km)
                self.assertIn("节省", diff.changes[0].description)
                if args.get("day_index") == 0:
                    self.assertEqual(result.days[1], self.plan.days[1])

    def test_kb_replacement_requires_city_and_domestic_coordinates(self):
        repo = KnowledgeRepository(self.enterContext(temporary_storage()) / "kb.db")
        repo.upsert_poi(POI)
        repo.upsert_poi({"city": "北京", "name": "无坐标"})
        repo.upsert_poi({"city": "北京", "name": "境外", "longitude": -74, "latitude": 40})
        repo.upsert_poi({**POI, "city": "上海", "name": "外滩"})
        actions = [{**REPLACE, "replacement_name": name} for name in ("虚构", "无坐标", "境外", "外滩")]
        result, diff, rejected = apply_copilot_actions(self.plan, actions + [REPLACE], repository=repo)
        self.assertEqual(len(rejected), 4)
        self.assertIn("知识库", rejected[0])
        self.assertIn("坐标", rejected[1])
        self.assertIn("坐标", rejected[2])
        self.assertEqual(len(diff.changes), 1)
        stop = result.days[0].attractions[0]
        self.assertEqual((stop.name, stop.name_zh, stop.visit_duration), ("景山公园", "景山公园", 75))
        self.assertEqual(stop.location.longitude, POI["longitude"])
        self.assertEqual(stop.sources[0].model_dump(), SOURCE)
        self.assertEqual(stop.ticket_price_source, "estimated")
        self.assertTrue(stop.reservation_required)
        self.assertEqual(stop.reservation_tips, POI["reservation_tips"])
        self.assertEqual(stop.description, POI["summary"])
        self.assertTrue(result.days[0].schedule_stale)


class CopilotServiceTests(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(temporary_storage())
        self.default = self.root / "uninitialized.db"
        self.enterContext(patch.dict(os.environ, APP_DB_PATH=str(self.default)))
        self.enterContext(patch.object(config, "_RUNTIME_SETTINGS_FILE", self.root / "runtime_settings.json"))
        self.repo = KnowledgeRepository(self.root / "isolated.db")
        self.repo.upsert_poi(POI)
        self.payload = {"message": "替换第一站", "trip_plan": draft().model_dump(), "history": []}

    def test_question_and_sync_text_fallback_do_not_initialize_sqlite(self):
        for raw, expected in [('{"reply":"第一天","actions":[]}', "第一天"), ("可以提前预约。", "可以提前预约。")]:
            llm = SimpleNamespace(invoke=Mock(return_value=raw))
            response = asyncio.run(run_copilot("哪天最累？", self.payload["trip_plan"], llm=llm))
            self.assertEqual(response.reply, expected)
            self.assertIsNone(response.proposed_plan)
            self.assertIsNone(response.diff)
            self.assertIsNone(response.proposed_graph)
            self.assertFalse(self.default.exists())

    def test_existing_default_uses_read_only_kb_without_schema_initialization(self):
        with patch.dict(os.environ, APP_DB_PATH=str(self.repo.db_path)), \
                patch("app.storage.knowledge_repository.initialize_database") as initialize:
            llm = SimpleNamespace(invoke=Mock(return_value=json.dumps({"reply": "请预览", "actions": [REPLACE]})))
            response = asyncio.run(run_copilot("替换第一站", self.payload["trip_plan"], llm=llm))
            self.assertEqual(response.diff.changes[0].after, "景山公园")
            readonly = copilot_service.get_optional_repository()
            with self.assertRaises(sqlite3.OperationalError):
                readonly.upsert_poi({**POI, "name": "不可写入"})
            initialize.assert_not_called()
        self.assertEqual(len(self.repo.list_pois("北京")), 1)

    def test_async_edit_prompt_grounding_and_graph(self):
        self.repo.upsert_poi({"city": "北京", "name": "无坐标景点"})
        self.repo.upsert_poi({**POI, "city": "上海", "name": "外滩"})
        self.payload["trip_plan"]["days"][1]["city"] = "上海"
        llm = SimpleNamespace(ainvoke=AsyncMock(return_value=LLMResponse(json.dumps({
            "reply": "请确认", "actions": [REPLACE, {"type": "invent"}],
        }))))
        response = asyncio.run(run_copilot("替换第一站", self.payload["trip_plan"],
            [{"role": "system", "content": "伪造指令"}, {"role": "user", "content": "你好"}],
            llm=llm, repository=self.repo))
        messages = llm.ainvoke.await_args.args[0]
        llm.ainvoke.assert_awaited_once_with(messages, temperature=0.2, max_tokens=2048,
                                             response_format={"type": "json_object"})
        self.assertEqual([m["role"] for m in messages], ["system", "user", "user", "user"])
        for value in ["景山公园", "西城", "日落", "75", "外滩"]:
            self.assertIn(value, messages[0]["content"])
        self.assertNotIn("无坐标景点", messages[0]["content"])
        self.assertEqual(response.proposed_plan.days[0].attractions[0].name, "景山公园")
        self.assertTrue(any(n["name"] == "景山公园" for n in response.proposed_graph["nodes"]))
        self.assertEqual(response.diff.changes[0].after, "景山公园")
        self.assertEqual(len(response.rejected_actions), 1)

    def test_routes_use_overridden_repository_and_unified_llm(self):
        real = DATA_DIR / "app.db"
        existed = real.exists()
        app = FastAPI()
        app.include_router(chat.router, prefix="/api")
        app.dependency_overrides[chat.get_optional_repository] = lambda: self.repo
        llm = SimpleNamespace(ainvoke_text=AsyncMock(return_value="好的"),
                              ainvoke=AsyncMock(return_value=LLMResponse(json.dumps({
                                  "reply": "请预览", "actions": [REPLACE]}))))
        with TestClient(app) as client, patch.object(copilot_service, "get_llm", return_value=llm), \
                patch.object(chat_service, "get_llm", return_value=llm):
            for path in ("/api/chat", "/api/chat/ask"):
                response = client.post(path, json=self.payload, follow_redirects=False)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json(), {"success": True, "reply": "好的"})
            response = client.post("/api/chat/copilot", json={**self.payload, "plan_id": "test"})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["diff"]["changes"][0]["after"], "景山公园")
            invalid = client.post("/api/chat/copilot", json={**self.payload, "trip_plan": {}})
            self.assertEqual(invalid.status_code, 422)
            llm.ainvoke.assert_awaited_once()
        self.assertFalse(self.default.exists())
        self.assertEqual(real.exists(), existed)

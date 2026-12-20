"""P7–P9. Offline checks of identities, provenance, previews and immutable revisions."""
from contextlib import nullcontext
import json
import unittest
from unittest.mock import patch

import httpx
from fastapi import FastAPI

from app.api.routes import trip
from app.models.schemas import Hotel, Location, SourceReference, TripPlanResponse, TripWarning
from app.planner.response_parser import parse_trip_plan
from app.planner.supervisor import Supervisor
from app.services.decisions import ensure_visits, reconcile_visits
from app.services.knowledge_graph_service import build_knowledge_graph
from app.services.task_manager import TripTaskManager
from app.storage.trip_repository import TripRepository
from evals.runner import _isolated, STAGED_SCENARIOS
from evals.staged import run_staged
from test_domestic_planning import plan, temporary_storage
from test_supervisor import Maps, closed, review
from test_planner_pipeline import request, response


class DecisionTests(unittest.IsolatedAsyncioTestCase):
    def test_graph_categories_do_not_use_severity_as_conflict(self):
        draft = plan()
        draft.days[0].warnings = [
            TripWarning(code=code, message=code, severity="info", attraction_index=i)
            for code, i in [("estimate_notice", 0), ("hours_unknown", None), ("closed_day", None)]]
        graph = build_knowledge_graph(draft)
        levels = {n["code"]: n["warning_kind"] for n in graph["nodes"] if "code" in n}
        self.assertEqual(levels, {"estimate_notice": "notice", "hours_unknown": "unknown", "closed_day": "conflict"})
        stop = next(n for n in graph["nodes"] if n["node_type"] == "attraction")
        self.assertFalse(stop["has_warning"])

    def test_visit_ids_follow_occurrences_even_with_duplicate_poi(self):
        draft = plan()
        stops = draft.days[0].attractions
        stops[0].poi_id = "same"
        stops.append(stops[0].model_copy(deep=True))
        ensure_visits(draft, initial=True)
        ids = [a.visit_id for a in stops]
        self.assertEqual(len(set(ids)), 2)
        stops.reverse()
        ensure_visits(draft)
        self.assertEqual([a.visit_id for a in stops], ids[::-1])
        graph = build_knowledge_graph(draft)
        self.assertEqual([n["visit_id"] for n in graph["nodes"] if n.get("visit_id") and n["day_index"] == 0],
                         ids[::-1])

    def test_replacement_cannot_reuse_an_old_explanation_or_booking_tip(self):
        saved = plan()
        ensure_visits(saved)
        original = saved.days[0].attractions[0]
        original.sources = [SourceReference(kind="note", url="fixture://old", title="原出处", fetched_at="")]
        original.reservation_required, original.reservation_tips = True, "提前预约"
        draft = saved.model_copy(deep=True)
        draft.days[0].attractions[0].name = "新景点"
        reconcile_visits(draft, saved)
        new = draft.days[0].attractions[0]
        self.assertNotEqual(original.visit_id, new.visit_id)
        self.assertFalse(new.sources or new.reservation_required or new.reservation_tips)
        self.assertTrue(original.sources)

    def test_model_generated_record_and_visit_id_are_discarded(self):
        raw = json.loads(response("北京"))
        raw["decisions"] = [{"summary": "虚构决策"}]
        raw["days"][0]["attractions"][0]["visit_id"] = "forged"
        parsed = parse_trip_plan(json.dumps(raw), request("北京"))
        self.assertFalse(parsed.decisions)
        self.assertFalse(parsed.days[0].attractions[0].visit_id)

    async def test_structural_repair_cites_actual_checks(self):
        with _isolated() as repo:
            result, *_ = await run_staged(STAGED_SCENARIOS[1], repo)
        record = next(r for r in result.decisions if r.kind == "structure")
        self.assertIn("DUPLICATE_STOP", record.codes)
        self.assertTrue(record.evidence)
        self.assertIn(result.days[1].attractions[0].visit_id, record.visit_ids)
        self.assertLess(record.after_count, record.before_count)

    async def test_confirmed_repair_has_before_after_and_clean_plan_has_none(self):
        draft = plan()
        ensure_visits(draft)
        original = draft.days[0].attractions[0].visit_id
        result = await Supervisor().run(review(draft), closed())
        record, = result.decisions
        self.assertEqual(record.codes, ["closed_day"])
        self.assertIn(original, record.visit_ids)
        self.assertEqual(original, result.days[1].attractions[0].visit_id)
        self.assertEqual((record.before_count, record.after_count), (1, 0))
        self.assertIn("故宫", record.before[0])
        self.assertIn("故宫", record.after[1])
        self.assertTrue(record.checked_at and record.evidence)
        self.assertFalse((await Supervisor().run(review(plan()), Maps())).decisions)


class ImpactApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.repo = TripRepository(self.enterContext(temporary_storage()) / "trips.db")
        self.manager = TripTaskManager(self.repo)
        self.enterContext(patch.object(trip, "task_manager", self.manager))
        self.manager.create_task("p")
        self.draft = plan()
        ensure_visits(self.draft, initial=True)
        self.manager.update_task("p", status="completed", result=TripPlanResponse(
            success=True, data=self.draft, plan_id="p"), strict=True)
        app = FastAPI()
        app.include_router(trip.router)
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test/trip/plans/"))
        self.data = {"plan": self.draft.model_dump(mode="json"), "expected_revision": 1}

    async def test_two_day_recheck_reuses_changed_hotel_and_never_saves(self):
        maps = Maps(travel=35)
        self.data["plan"]["days"][0]["hotel"] = Hotel(name="新酒店",
            location=Location(longitude=116.5, latitude=39.8)).model_dump(mode="json")
        with patch.object(trip, "DomesticMapClient", return_value=nullcontext(maps)):
            result = await self.client.post("p/check-impact", json={**self.data, "day_indices": [1, 0, 1]})
        self.assertEqual(result.status_code, 200, result.text)
        a, b = result.json()["data"]["days"]
        self.assertEqual(a["timeline"]["outbound_minutes"], 35)
        self.assertEqual(b["timeline"]["inbound_minutes"], 35)
        self.assertEqual(len(maps.lookups), 2)
        self.assertEqual(len(self.manager.list_revisions("p")), 1)
        self.assertIsNone(self.repo.get_task("p")["result"]["data"]["days"][0]["hotel"])

    async def test_invalid_or_outdated_recheck_rejected(self):
        for indices, rev, status in [([], 1, 422), ([-1], 1, 422), ([2], 1, 422), ([0], 2, 409)]:
            res = await self.client.post("p/check-impact", json={**self.data, "day_indices": indices,
                                                                    "expected_revision": rev})
            self.assertEqual(res.status_code, status)

    async def test_only_server_approved_evidence_survives_save_and_restart(self):
        with patch.object(trip, "DomesticMapClient", side_effect=lambda: nullcontext(closed())):
            preview = await self.client.post("p/repair-preview", json={**self.data, "day_index": 0})
            candidate = preview.json()["data"]
            self.assertEqual(len(self.manager.list_revisions("p")), 1)
            self.assertFalse(self.repo.get_task("p")["result"]["data"]["decisions"])
            original = candidate["decisions"][0].copy()
            self.assertEqual(len(self.repo.repair_proofs("p", 1)), 1)
            trip.task_manager = TripTaskManager(self.repo)
            trip.task_manager.bootstrap()
            candidate["decisions"][0]["summary"] = "虚构原因"
            candidate["decisions"].append({**original, "id": "forged"})
            candidate["decisions"].append(original)
            saved = await self.client.put("p", json={"plan": candidate, "expected_revision": 1})
            self.assertEqual(saved.status_code, 200, saved.text)
            self.assertFalse(self.repo.repair_proofs("p", 1))
        restored = TripTaskManager(self.repo)
        restored.bootstrap()
        self.assertEqual(restored.get_revision("p", 2)["plan"]["decisions"], [original])
        self.assertFalse(restored.get_revision("p", 1)["plan"]["decisions"])
        self.assertEqual(original["revision"], 2)

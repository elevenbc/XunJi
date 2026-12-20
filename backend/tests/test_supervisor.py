"""Offline integration tests for generation, limited repair and preview."""
import asyncio
import unittest
from contextlib import nullcontext
from time import perf_counter
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException

from app.api.routes import trip
from app.models.schemas import Hotel, Location, TripDayRequest, TripPlanResponse
from app.planner.candidates import CandidateRegistry, POICandidate
from app.planner.pipeline import DomesticTripPlanner
from app.planner.review import PlanningState, Proposal, inspect_plan
from app.planner.supervisor import Supervisor
from app.services.domestic_trip_service import DomesticMapClient
from app.services.llm_service import LLMResponse
from evals.runner import _isolated
from evals.scenarios import STAGED_SCENARIOS
from evals.staged import StagedMaps, StagedModel
from test_domestic_planning import attraction, plan
from test_planner_pipeline import request, response


class Maps:
    def __init__(self, hours=None, travel=10):
        self.hours = hours or {}
        self.travel = AsyncMock(return_value=travel)
        self.lookups = []

    async def lookup(self, stop, city):
        self.lookups.append(stop.name)
        return {"name": stop.name, "id": stop.name,
                "location": f"{stop.location.longitude},{stop.location.latitude}",
                "business": {"opentime_week": self.hours.get(stop.name, "24小时")}}


def review(draft):
    return PlanningState(draft, perf_counter() + 15)


def closed():
    return Maps({"故宫博物院": "周一闭馆；周二至周日 09:00-17:00"})


def pair():
    draft = plan()
    draft.days[0].attractions.append(attraction("景山公园"))
    return draft


class SupervisorTests(unittest.IsolatedAsyncioTestCase):
    async def test_clean_fast_path_does_not_repeat_calls(self):
        state, maps = review(plan()), Maps()
        result = await Supervisor().run(state, maps)
        self.assertEqual((state.attempts, state.stop_reason), (0, "verified"))
        self.assertEqual(len(maps.lookups), 2)
        self.assertTrue(all(d.timeline.status == "PASS" for d in result.days))

    async def test_exchange_after_optimization_then_verify_final_order(self):
        draft = pair()
        state = review(draft)
        result = await Supervisor().run(state, Maps({"景山公园": "09:00-11:05"}))
        self.assertEqual(result.days[0].attractions[0].name, "景山公园")
        self.assertEqual(draft.days[0].attractions[0].name, "故宫博物院")
        self.assertEqual(result.days[0].timeline.status, "PASS")
        self.assertEqual(state.version, 1)
        self.assertFalse(state.cross_attempts)
        self.assertEqual(result.budget.total, 250)

    async def test_wait_instead_of_swap(self):
        state = review(pair())
        result = await Supervisor().run(state, Maps({"景山公园": "11:30-18:00"}))
        self.assertEqual(result.days[0].wait_before, {1: 20})
        self.assertEqual(result.days[0].attractions[1].estimated_arrival, "11:30")
        self.assertEqual(state.version, 1)

    async def test_earlier_first_arrival_is_preview_only(self):
        maps = Maps({"故宫博物院": "08:00-10:30,13:00-17:00"})
        draft = plan()
        auto = await Supervisor().run(review(draft), maps)
        self.assertEqual(auto.days[0].start_time, "09:00")
        state = review(auto)
        preview = await Supervisor().run(state, maps, preview_day=0)
        self.assertEqual(preview.days[0].start_time, "08:30")
        self.assertEqual(preview.days[0].timeline.status, "PASS")
        self.assertIn("09:00", state.changes[0])
        self.assertEqual(auto.days[0].start_time, "09:00")

    async def test_cross_day_swap_preserves_all_stops(self):
        state = review(plan())
        result = await Supervisor().run(state, closed())
        self.assertEqual(state.cross_attempts, 1)
        self.assertEqual([d.attractions[0].name for d in result.days], ["天坛公园", "故宫博物院"])
        self.assertTrue(all(d.timeline.status == "PASS" for d in result.days))

    async def test_overnight_comparison_checks_both_legs_and_keeps_booking(self):
        state, maps = review(plan()), Maps()
        a, b = state.plan.days
        a.transportation = b.transportation = "自驾"
        a.timing.max_driving_minutes = 240
        a.hotel = Hotel(name="已选酒店", poi_id="end", location=Location(longitude=120, latitude=39.9))
        b.attractions[0].location = Location(longitude=120.2, latitude=39.9)
        state.registry = CandidateRegistry()
        state.registry.register(POICandidate(name="中途酒店", region="测试", zones=["中途镇"], role="hotel",
            poi_id="mid", location=Location(longitude=118, latitude=39.9),
            sources=[dict(kind="amap", title="中途酒店", url="https://www.amap.com/detail/mid", fetched_at="test")]))

        async def durations(origin, dest, *_):
            if "118.0," in origin or "118.0," in dest:
                return 170
            return 330 if dest.startswith("120.0,") else 20
        maps.travel.side_effect = durations
        result = await Supervisor().run(state, maps)
        self.assertEqual(result.days[0].hotel, a.hotel)
        note = next(w.message for w in result.days[0].warnings if w.code == "overnight_review")
        self.assertIn("330/20", note)
        self.assertIn("170/170", note)
        self.assertEqual(result.days[0].timeline.status, "FAIL_HARD")

    async def test_concurrent_hotel_edit_aborts_pending_review(self):
        state = review(plan())
        sup, maps = Supervisor(), closed()
        state.plan = await sup.critic.check(state.plan, maps, [0, 1])
        state.issues = inspect_plan(state, state.plan)
        patch_request = sup.route.propose(state, state.issues[0])
        lookup = maps.lookup

        async def edit(stop, city):
            state.plan.days[0].hotel = Hotel(name="新酒店")
            return await lookup(stop, city)
        maps.lookup = edit
        self.assertFalse(await sup.commit(state, patch_request, maps))
        self.assertEqual(state.plan.days[0].hotel.name, "新酒店")
        self.assertEqual(state.plan.days[0].attractions[0].name, "故宫博物院")

    async def test_loop_and_transfer_days_do_not_swap(self):
        for kind in ("regional_loop", "transfer"):
            state = review(plan())
            if kind == "regional_loop":
                state.plan.route_mode = kind
            else:
                state.plan.days[1].is_transfer_day = True
            result = await Supervisor().run(state, closed(), preview_day=0)
            self.assertEqual(state.attempts, 0)
            self.assertEqual(result.days[0].attractions[0].name, "故宫博物院")

    async def test_two_attempt_cap_and_no_repair_after_cancellation(self):
        draft = pair()
        draft.days[1].attractions.append(attraction("颐和园"))
        state = review(draft)
        state.attempts = 1
        maps = Maps({"景山公园": "09:00-11:05", "颐和园": "09:00-11:05"})
        await Supervisor().run(state, maps)
        self.assertEqual((state.attempts, state.version, state.stop_reason), (2, 1, "attempt_limit"))
        maps.travel.side_effect = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await Supervisor().run(review(draft), maps)

    async def test_locked_stop_only_moves_in_opt_in_preview(self):
        draft = plan()
        draft.days[0].attractions[0].locked = True
        auto = review(draft)
        original = await Supervisor().run(auto, closed())
        self.assertEqual(auto.version, 0)
        self.assertIn("locked_review", [w.code for w in original.days[0].warnings])
        preview = review(original)
        changed = await Supervisor().run(preview, closed(), preview_day=0)
        self.assertEqual(preview.version, 1)
        self.assertTrue(changed.days[1].attractions[0].locked)
        self.assertTrue(original.days[0].attractions[0].locked)
        self.assertEqual(original.days[0].attractions[0].name, "故宫博物院")

    async def test_new_violation_rejects_trial_and_consumes_one_cross_attempt(self):
        state, maps = review(plan()), closed()
        maps.hours["天坛公园"] = maps.hours["故宫博物院"]
        result = await Supervisor().run(state, maps)
        self.assertEqual((state.attempts, state.cross_attempts, state.version), (1, 1, 0))
        self.assertEqual(result.days[0].attractions[0].name, "故宫博物院")
        self.assertEqual(result.days[0].timeline.status, "FAIL_HARD")

    async def test_critical_unknown_cannot_replace_conflict(self):
        state = review(pair())
        supervisor = Supervisor()
        maps = Maps({"景山公园": "09:00-11:05"})
        state.plan = await supervisor.critic.check(state.plan, maps, [0, 1])
        state.issues = inspect_plan(state, state.plan)
        proposal = supervisor.schedule.propose(state, state.issues[0])
        maps.travel.return_value = None
        self.assertFalse(await supervisor.commit(state, proposal, maps))
        self.assertEqual(state.version, 0)

    async def test_rejects_stale_invalid_or_unrelated_patch(self):
        state = review(plan())
        sup = Supervisor()
        state.plan = await sup.critic.check(state.plan, closed(), [0, 1])
        state.issues = inspect_plan(state, state.plan)
        for proposal in (Proposal(1, "closed_day", (0, 0), (1, 0)),
                         Proposal(0, "closed_day", (0, 0), (-1, 0)),
                         Proposal(0, "outside_hours", (0, 0), (1, 0))):
            self.assertFalse(await sup.commit(state, proposal, closed()))

    async def test_only_missing_poi_retried(self):
        state = review(pair())
        async with DomesticMapClient(api_key="") as maps:
            queried = []

            async def lookup(path, params):
                name = params["keywords"]
                queried.append(name)
                hours = "" if name == "景山公园" else "24小时"
                return {"pois": [{"name": name, "id": name, "location": "116.397,39.918",
                                  "business": {"opentime_week": hours}}]}
            maps._get = lookup
            maps.travel = AsyncMock(return_value=12)
            await Supervisor().run(state, maps)
        self.assertTrue(state.refreshed)
        self.assertEqual(queried.count("景山公园"), 2)
        self.assertEqual(queried.count("故宫博物院"), 1)
        self.assertEqual(queried.count("天坛公园"), 1)
        self.assertEqual(state.plan.days[0].timeline.status, "WARN_UNVERIFIED")

    async def test_deadline_does_not_discard_the_plan(self):
        state = PlanningState(plan(), perf_counter() + 0.17)
        maps = Maps()

        async def hang(*args):
            await asyncio.Event().wait()
        maps.lookup = hang
        result = await asyncio.wait_for(Supervisor().run(state, maps), 2)
        self.assertEqual(state.stop_reason, "deadline")
        self.assertTrue(all(d.timeline.status == "WARN_UNVERIFIED" and d.schedule_stale for d in result.days))

    async def test_preview_requests_recheck_revision_without_persisting(self):
        draft = plan()
        draft.days[0].attractions[0].locked = True
        saved = TripPlanResponse(data=draft, success=True, revision=4)
        req = TripDayRequest(plan=draft, day_index=0, expected_revision=4)
        with patch.object(trip, "_saved_plan", return_value=({}, saved)) as latest, \
                patch.object(trip, "DomesticMapClient", return_value=nullcontext(closed())), \
                patch.object(trip.task_manager, "save_plan_revision") as write:
            preview = await trip.preview_repair("1234abcd", req)
            self.assertEqual(preview.revision, 4)
            self.assertTrue(preview.data.days[1].attractions[0].locked)
            self.assertTrue(draft.days[0].attractions[0].locked)
            latest.side_effect = [({}, saved), HTTPException(status_code=409)]
            with self.assertRaises(HTTPException) as conflict:
                await trip.preview_repair("1234abcd", req)
            self.assertEqual(conflict.exception.status_code, 409)
            write.assert_not_called()

    async def test_legacy_generation_checks_once_and_does_not_add_llm_call(self):
        maps = Maps()
        provider = SimpleNamespace(aget_weather=AsyncMock(return_value=[]), asearch_poi=AsyncMock(return_value=[]))
        llm = SimpleNamespace(ainvoke=AsyncMock(return_value=LLMResponse(response("北京"))))
        with _isolated() as repo, patch("app.services.xhs_service.search_xhs_attractions", return_value=""):
            planner = DomesticTripPlanner(llm, provider, repo, verification_factory=lambda: nullcontext(maps))
            result = await planner.plan_trip(request("北京"))
        self.assertEqual(result.days[0].timeline.status, "PASS")
        self.assertEqual(maps.lookups, ["公园"])
        llm.ainvoke.assert_awaited_once()

    async def test_staged_plan_uses_same_reviewer_and_shared_repair_budget(self):
        case = STAGED_SCENARIOS[1]
        with _isolated() as repo, patch("app.services.xhs_service.search_xhs_attractions", return_value=""):
            model = StagedModel(case)
            planner = DomesticTripPlanner(model, StagedMaps(case), repo, verification_factory=lambda: nullcontext(Maps()))
            result = await planner.plan_trip(case.request())
        self.assertTrue(all(d.timeline is not None for d in result.days))
        self.assertEqual(len(model.prompts), 3)
        self.assertEqual(planner.last_metrics.review_attempts, 1)
        self.assertIn("feasibility", planner.last_metrics.stage_ms)

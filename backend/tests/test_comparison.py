"""Offline coverage of active retrieval, durable interruptions and HTTP confirmation."""
import asyncio
from contextlib import nullcontext
from dataclasses import replace
import unittest
from time import perf_counter
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI

from app.api.routes import trip
from app.knowledge_graph.retriever import retrieve_city_subgraph
from app.models.schemas import DayTimeline, PlanningReport, SourceReference, TripWarning
from app.planner.pipeline import DomesticTripPlanner
from evals.runner import _isolated, STAGED_SCENARIOS
from evals.staged import StagedMaps, StagedModel
from evals.performance import benchmark
from app.planner.comparison import (Checkpoint, PendingChoice, clear_comparison, rank_plans,
                                    resume_comparison, start_comparison)
from app.services.task_manager import TripTaskManager
from app.storage.knowledge_repository import KnowledgeRepository
from app.storage.trip_repository import RevisionConflict, TripRepository
from test_domestic_planning import temporary_storage, plan
from test_planner_pipeline import request


SOURCE = SourceReference(kind="note", url="https://example.org", title="资料", fetched_at="2026-01-01")


def candidate(other=False):
    p = plan()
    p.planning_report = PlanningReport(tokens=123)
    for d in p.days:
        d.schedule_stale = False
        d.timeline = DayTimeline(status="PASS", total_minutes=200 if other else 300)
        d.attractions[0].sources = [SOURCE]
    if other:
        p.days[0].attractions[0].name = "景山公园"
    return p


class ComparisonTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = self.enterContext(temporary_storage()) / "tasks.db"
        self.cp = Checkpoint(self.db, "route")
        self.build = AsyncMock(side_effect=[candidate(), candidate(True)])

    async def start(self):
        return await start_comparison(self.cp, self.build, perf_counter()+60, AsyncMock())

    async def test_resume_from_disk_does_not_regenerate(self):
        pending = await self.start()
        self.assertIsInstance(pending, PendingChoice)
        self.assertEqual(pending.payload["recommended"], "alternative")
        self.assertNotIn("planning_brief", str(pending.payload))
        recheck = AsyncMock()
        with self.assertRaises(ValueError):
            await resume_comparison(self.cp, "invalid", recheck)
        selected = await resume_comparison(self.cp, "alternative", recheck)
        self.assertEqual(selected.days[0].attractions[0].name, "景山公园")
        self.assertEqual(selected.planning_report.comparison_tokens, 246)
        self.assertEqual(selected, await resume_comparison(self.cp, "alternative", recheck))
        with self.assertRaises(ValueError):
            await resume_comparison(self.cp, "primary", recheck)
        recheck.assert_not_called()
        self.assertEqual(self.build.await_count, 2)
        await clear_comparison(self.cp)
        with self.assertRaises(ValueError):
            await resume_comparison(self.cp, "alternative", recheck)

    async def test_stale_rechecks_and_network_failure_is_retryable(self):
        with patch("app.planner.comparison.time", return_value=1):
            await self.start()
        with self.assertRaises(TimeoutError):
            await resume_comparison(self.cp, "primary", AsyncMock(side_effect=TimeoutError))
        recheck = AsyncMock(side_effect=lambda p: p)
        result = await resume_comparison(self.cp, "alternative", recheck)
        recheck.assert_awaited_once()
        self.assertIn("15 分钟", result.collection_notices[-1])

    async def test_optional_branch_failure_keeps_primary(self):
        self.build.side_effect = [candidate(), TimeoutError()]
        result = await self.start()
        self.assertEqual(result.planning_report.selected_route, "综合安排")
        self.assertTrue(result.collection_notices)

    async def test_choice_keeps_minimal_comparison_after_cleanup_even_if_user_disagrees(self):
        await self.start()
        plan = await resume_comparison(self.cp, "primary", AsyncMock())
        await clear_comparison(self.cp)
        snapshot = plan.planning_report.comparison
        self.assertEqual((snapshot.recommended, snapshot.selected), ("alternative", "primary"))
        self.assertEqual([o.peak_minutes for o in snapshot.options], [200, 300])
        self.assertNotIn("景山公园", snapshot.model_dump_json())

    async def test_equal_scores_do_not_claim_a_recommendation(self):
        second = candidate()
        second.days[0].attractions[0].name = "景山公园"
        self.build.side_effect = [candidate(), second]
        self.assertIsNone((await self.start()).payload["recommended"])
        result = await resume_comparison(self.cp, "alternative", AsyncMock())
        self.assertIsNone(result.planning_report.comparison.recommended)

    async def test_low_budget_skips_extra_model(self):
        result = await start_comparison(self.cp, self.build, perf_counter()+3, AsyncMock())
        self.build.assert_awaited_once_with(None)
        self.assertEqual(result.days, candidate().days)

    async def test_checkpoint_failure_never_repeats_the_primary(self):
        case = STAGED_SCENARIOS[2]
        req = case.request()
        req.compare_routes = True
        for after_build in (False, True):
            async def interrupted(checkpoint, build, deadline, notify):
                if after_build:
                    await build(None)
                raise OSError("disk unavailable")

            maps, model = StagedMaps(case), StagedModel(case)
            with (_isolated() as repo, patch("app.services.xhs_service.search_xhs_attractions", return_value="攻略"),
                  patch("app.planner.pipeline.start_comparison", interrupted)):
                planner = DomesticTripPlanner(model, maps, repo, verification_factory=lambda: nullcontext(maps))
                result = await planner.plan_trip(req, checkpoint=self.cp)
            self.assertEqual(len(model.prompts), 2)
            self.assertIn("暂时无法比较", result.collection_notices[-1])
            self.assertEqual(result.days[0].attractions[0].name, "将军山滑雪场")

    def test_no_new_conflict_or_masking_with_unknown(self):
        base, alt = candidate(), candidate(True)
        base.days[0].warnings = [TripWarning(code="closed_day", message="闭馆", attraction_index=0)]
        alt.days[0].warnings = [TripWarning(code="travel_unknown", message="未知")]
        self.assertEqual(len(rank_plans(base, alt)), 1)
        alt.days[0].warnings = base.days[0].warnings
        self.assertEqual(len(rank_plans(base, alt)), 1)

    async def test_two_stage_pipeline_reuses_research_and_saves_only_the_selected_plan(self):
        case = replace(STAGED_SCENARIOS[1], duplicate=False)
        maps = StagedMaps(case)
        models = [StagedModel(case), StagedModel(replace(case, days=case.days[::-1]))]
        async def generate(messages, **kwargs):
            return await models[int(len(models[0].prompts) >= 2)].ainvoke(messages, **kwargs)
        model = AsyncMock()
        model.ainvoke.side_effect = generate
        req = case.request()
        req.compare_routes = True
        with _isolated() as repo, patch("app.services.xhs_service.search_xhs_attractions",
                                        return_value="攻略") as guides:
            planner = DomesticTripPlanner(model, maps, repo, verification_factory=lambda: nullcontext(maps))
            result = await planner.plan_trip(req, checkpoint=self.cp)
            self.assertIsInstance(result, PendingChoice)
            guides.assert_called_once()
            self.assertEqual(len(maps.weather), 1)
            self.assertIn("比较目标", models[1].prompts[1])
            saved = await resume_comparison(self.cp, "alternative", AsyncMock())
            self.assertEqual(saved.days[0].attractions[0].name, "景山公园")
            self.assertEqual(saved.planning_report.llm_calls, 4)
            self.assertEqual(saved.planning_report.comparison_tokens, 200)
            self.assertIn("collect", saved.planning_report.stage_ms)

    async def test_full_pipeline_control_matches_comparison_and_reuses_maps(self):
        result = await benchmark(1)
        self.assertEqual(result["single"]["avg_map_calls"], result["compare"]["avg_map_calls"])
        self.assertEqual(result["compare"]["avg_calls"], 2)
        self.assertEqual(result["compare"]["avg_conflicts"], 0)

    def test_duplicate_unverified_lock_and_missing_priority_rejected(self):
        base = candidate()
        self.assertEqual(len(rank_plans(base, candidate())), 1)
        for change in ("sources", "locked", "schedule_stale", "priority"):
            alt = candidate(True)
            if change == "priority":
                base.planning_brief = {"priority_spots": ["故宫"]}
            elif change == "schedule_stale":
                alt.days[0].schedule_stale = True
            else:
                setattr(alt.days[0].attractions[0], change, [] if change == "sources" else True)
            self.assertEqual(len(rank_plans(base, alt)), 1)

    async def test_restart_stream_poll_and_exactly_one_revision(self):
        app = FastAPI()
        app.include_router(trip.router)
        repo = TripRepository(self.db)
        req = request("北京")
        req.compare_routes = True
        manager = TripTaskManager(repo)
        manager.create_task("route", request_payload=req.model_dump(mode="json"))
        async def generate(request, progress_callback, checkpoint):
            return await start_comparison(checkpoint, self.build, perf_counter()+60, progress_callback)
        with patch.object(trip, "task_manager", manager), patch.object(trip, "get_trip_planner_agent") as agent:
            agent.return_value.plan_trip = generate
            await trip._run_trip_planning("route", req)
            self.assertFalse(manager.list_history())
            self.assertFalse(manager.list_revisions("route"))
        restored = TripTaskManager(repo)
        restored.bootstrap()
        with patch.object(trip, "task_manager", restored):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
                event = (await c.get("/trip/status/route")).json()
                self.assertEqual(event["status"], "waiting")
                self.assertNotIn("result", event)
                self.assertEqual([e async for e in restored.events("route")], [event])
                self.assertIn('"choice"', (await c.get("/trip/stream/route")).text)
                url = "/trip/tasks/route/choice"
                self.assertEqual((await c.post(url, json={"route_id": "bad"})).status_code, 422)
                self.assertEqual((await c.post(url, json={"route_id": "primary", "data": {}})).status_code, 422)
                replies = await asyncio.gather(*(c.post(url, json={"route_id": "alternative"}) for _ in range(2)))
                self.assertEqual(sorted(r.status_code for r in replies), [200, 409])
                self.assertEqual((await c.post(url, json={"route_id": "primary"})).status_code, 409)
                self.assertEqual(len(restored.list_revisions("route")), 1)
                self.assertEqual(len(restored.list_history()), 1)
                result = (await c.get("/trip/status/route")).json()["result"]
                self.assertEqual(result["data"]["planning_report"]["selected_route"], "轻松优先")

    async def test_failed_commit_can_resume_same_selection_without_model_replay(self):
        manager = TripTaskManager(TripRepository(self.db))
        manager.create_task("route", request_payload=request("北京").model_dump(mode="json"))
        pending = await self.start()
        waiting = manager.update_task("route", status="waiting", result=pending.payload, strict=True)
        selection = trip.RouteChoice(route_id="primary")
        with patch.object(trip, "task_manager", manager):
            with patch.object(manager.repository, "upsert_task", side_effect=OSError("write failed")):
                with self.assertRaises(trip.HTTPException) as failure:
                    await trip.choose_route("route", selection)
                self.assertEqual(failure.exception.status_code, 503)
            self.assertFalse(manager.list_revisions("route"))
            self.assertEqual(manager.get_task("route")["status"], "waiting")
            await trip.choose_route("route", selection)
            with self.assertRaises(RevisionConflict):
                TripRepository(self.db).upsert_task(waiting, expected_status="waiting")
            self.assertEqual(self.build.await_count, 2)
            self.assertEqual(len(manager.list_revisions("route")), 1)
            self.assertEqual(manager.get_task("route")["status"], "completed")

    def test_second_pass_bounded_and_excluded(self):
        repo = KnowledgeRepository(self.db)
        repo.save_ingestion("北京", [], [
            dict(city="北京", name=name, longitude=116.4+i/10, latitude=39.9, sources=[SOURCE.model_dump()])
            for i, name in enumerate(["故宫博物院", "北海公园", "景山公园"])], [])
        ctx = retrieve_city_subgraph("北京", repository=repo, free_text="故宫博物院", top_k_pois=1,
            goals=["北海公园", "景山公园", "缺失甲", "缺失乙", "缺失丙", "缺失丁"], exclusions=["景山"])
        self.assertEqual(ctx.gap_hits, ["北海公园"])
        self.assertEqual(len(ctx.gap_queries), 4)
        self.assertNotIn("景山", ctx.prompt_text)

    def test_rain_gap_requires_provenance_and_only_expands_nearby(self):
        repo = KnowledgeRepository(self.db)
        repo.save_ingestion("北京", [], [
            dict(city="北京", name=name, longitude=x, latitude=39.9,
                 sources=[] if name == "市博物馆" else [SOURCE.model_dump()])
            for name, x in [("北海公园", 116.6), ("市博物馆", 116.65), ("首都博物馆", 116.3),
                            ("街心公园", 116.301), ("远郊公园", 116.9)]],
            [("首都博物馆", "远郊公园", "note")])
        ctx = retrieve_city_subgraph("北京", repository=repo, top_k_pois=1, goals=[],
            preferences=["北海", "北海公园", "海公园"], weather_forecasts=["中雨"], free_text="北海公园")
        self.assertEqual(ctx.gap_hits, ["首都博物馆"])
        self.assertEqual([p["name"] for p in ctx.selected_pois], ["北海公园", "首都博物馆"])
        self.assertEqual([p["name"] for p in ctx.nearby_pois], ["街心公园"])

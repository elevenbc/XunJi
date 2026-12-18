"""Offline route, preview, pipeline and benchmark regressions."""

import json
import os
import unittest
from itertools import permutations
from time import perf_counter
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI

from app.api.routes import trip
from app.models.schemas import Attraction, DayPlan, TripPlan, TripPlanResponse, TripRequest
from app.planner.pipeline import DomesticTripPlanner
from app.planner.route_optimizer import (
    compute_day_distance_km, compute_plan_distance_km, optimize_day_order, optimize_plan_routes,
)
from app.services.geo import haversine_meters
from app.services.llm_service import LLMResponse
from app.services.task_manager import TripTaskManager
from app.storage.knowledge_repository import KnowledgeRepository
from app.storage.trip_repository import TripRepository
from evals.runner import format_markdown_report, run_benchmark
from test_domestic_planning import temporary_storage


def day(*offsets, locks=(), city="北京", transfer=False):
    return DayPlan(
        city=city, day_index=0, date="2026-10-19", is_transfer_day=transfer,
        description="游览", transportation="公共交通", accommodation="酒店", schedule_stale=False,
        attractions=[Attraction(
            name=f"站点{x}", address=city, visit_duration=45, description="参观", locked=i in locks,
            location={"longitude": 116.3 + x * .01, "latitude": 39.9},
        ) for i, x in enumerate(offsets)],
    )


def plan(*days):
    for i, item in enumerate(days):
        item.day_index = i
        item.date = f"2026-10-{19 + i}"
    return TripPlan(city=days[0].city, days=days, start_date=days[0].date, end_date=days[-1].date,
                    overall_suggestions="预约")


def names(item):
    return [a.name for a in item.attractions]


class RouteTests(unittest.TestCase):
    def test_zigzag_is_shorter_stable_and_deep_copied(self):
        original = day(0, 5, 1, 4, 2, 3)
        snapshot = original.model_dump()
        result, changed = optimize_day_order(original)
        self.assertTrue(changed)
        self.assertTrue(result.schedule_stale)
        self.assertLess(compute_day_distance_km(result), compute_day_distance_km(original))
        self.assertEqual(optimize_day_order(result), (result, False))
        result.attractions[0].location.latitude = 0
        self.assertEqual(original.model_dump(), snapshot)

    def test_exact_objective_includes_multiple_locked_slots(self):
        original = day(7, 1, 5, 3, 4, 0, 6, 2, locks=(1, 4, 6))
        result, changed = optimize_day_order(original)
        self.assertTrue(changed)
        for index in (1, 4, 6):
            self.assertEqual(result.attractions[index], original.attractions[index])
        free = [a for a in original.attractions if not a.locked]

        def cost(order):
            choices = iter(order)
            route = [a if a.locked else next(choices) for a in original.attractions]
            return compute_day_distance_km(original.model_copy(update={"attractions": route}))

        self.assertEqual(compute_day_distance_km(result), min(map(cost, permutations(free))))

    def test_domestic_filter_no_interday_legs_and_too_few_free_points(self):
        item = day(0, 1, 2, locks=(0,))
        item.attractions[1].location.longitude = -73
        km = round(haversine_meters((116.3, 39.9), (116.32, 39.9)) / 1000, 3)
        self.assertEqual(compute_day_distance_km(item), km)
        self.assertEqual(compute_plan_distance_km(plan(item, day(50))), km)
        result, changed = optimize_day_order(item)
        self.assertFalse(changed)
        self.assertEqual(result, item)
        self.assertIsNot(result.attractions[0], item.attractions[0])
        self.assertEqual(optimize_plan_routes(plan(day()))[1]["reduction_pct"], 0)

    def test_micro_saving_and_ties_keep_original_schedule(self):
        original = day(0, 0.2, 0.1)
        self.assertEqual(optimize_day_order(original), (original, False))
        self.assertTrue(optimize_day_order(original, min_saving_km=0.01)[1])
        self.assertFalse(optimize_day_order(day(0, 1), min_saving_km=0)[1])

    def test_ten_free_stops_use_fast_deterministic_search(self):
        for original in (day(0, 9, 1, 8, 2, 7, 3, 6, 4, 5),
                         day(0, 9, 2, 7, 4, 5, 6, 3, 8, 1, 10, 11, locks=(2, 9))):
            started = perf_counter()
            result, changed = optimize_day_order(original)
            self.assertLess(perf_counter() - started, 1.0)
            self.assertTrue(changed)
            self.assertLess(compute_day_distance_km(result), compute_day_distance_km(original))
            self.assertEqual(result, optimize_day_order(original)[0])
            self.assertCountEqual(names(result), names(original))
            for index, stop in enumerate(original.attractions):
                if stop.locked:
                    self.assertEqual(result.attractions[index], stop)

    def test_cross_day_counts_and_stats(self):
        original = plan(day(0, 12), day(1, 11, 10))
        snapshot = original.model_dump()
        result, stats = optimize_plan_routes(original)
        self.assertEqual([len(d.attractions) for d in result.days], [2, 3])
        self.assertEqual(set(names(result.days[0])), {"站点0", "站点1"})
        self.assertTrue(all(d.schedule_stale for d in result.days))
        self.assertEqual(stats["cross_day_swaps"], 1)
        self.assertEqual(stats["before_km"], compute_plan_distance_km(original))
        self.assertEqual(stats["after_km"], compute_plan_distance_km(result))
        self.assertEqual(stats["saved_km"], round(stats["before_km"] - stats["after_km"], 3))
        self.assertGreater(stats["reduction_pct"], 80)
        self.assertEqual(original.model_dump(), snapshot)
        self.assertEqual(optimize_plan_routes(result)[1]["cross_day_swaps"], 0)

    def test_barriers_split_groups_but_allow_internal_reordering(self):
        for barrier in (day(2, 14, 3, city="天津"), day(2, 14, 3, transfer=True), day(2, 14, 3, locks=(0,))):
            with self.subTest(barrier=barrier):
                original = plan(day(0, 12), barrier, day(1, 11))
                result, stats = optimize_plan_routes(original)
                self.assertEqual(stats["cross_day_swaps"], 0)
                self.assertEqual(stats["days_reordered"], 1)
                for old, new in zip(original.days, result.days):
                    self.assertCountEqual(names(old), names(new))
                if barrier.attractions[0].locked:
                    self.assertEqual(result.days[1].attractions[0], barrier.attractions[0])

    def test_swaps_must_still_help_after_daily_threshold(self):
        original = plan(day(.04, .12, .28), day(.18, .14, .16))
        result, stats = optimize_plan_routes(original)
        self.assertEqual(result, original)
        self.assertEqual(stats["cross_day_swaps"], 0)
        _, unrestricted = optimize_plan_routes(original, min_saving_km=0)
        self.assertGreater(unrestricted["saved_km"], 0)

    def test_dense_cross_day_search_preserves_every_stop(self):
        original = plan(day(0, 20, 2, 22, 4, 24, 6, 26, 8, 28), day(1, 21, 3, 23, 5, 25, 7, 27, 9, 29))
        result, stats = optimize_plan_routes(original)
        self.assertGreater(stats["cross_day_swaps"], 0)
        self.assertLess(stats["after_km"], stats["before_km"])
        self.assertCountEqual([a.name for d in original.days for a in d.attractions],
                              [a.name for d in result.days for a in d.attractions])


class PipelineTests(unittest.IsolatedAsyncioTestCase):
    async def test_optimization_uses_evidence_coordinates_and_records_metrics(self):
        original = plan(day(0, 8, 1))
        raw = original.model_copy(deep=True)
        for stop in raw.days[0].attractions:
            stop.location.longitude = 0

        def collect(city, keywords, language, evidence, **kwargs):
            for stop in original.days[0].attractions:
                evidence[stop.name] = {"location": stop.location.model_dump()}
            return "候选"

        maps = SimpleNamespace(aget_weather=AsyncMock(return_value=[]), asearch_poi=AsyncMock(return_value=[]))
        model = SimpleNamespace(ainvoke=AsyncMock(return_value=LLMResponse(raw.model_dump_json())))
        repo = KnowledgeRepository(self.enterContext(temporary_storage()) / "eval.db")
        planner = DomesticTripPlanner(model, maps, repo)
        request = TripRequest(city=original.city, start_date=original.start_date, end_date=original.end_date,
                              travel_days=1, transportation="公共交通", accommodation="酒店")
        with patch("app.services.xhs_service.search_xhs_attractions", side_effect=collect):
            result = await planner.plan_trip(request)
        metrics = planner.last_metrics
        self.assertGreaterEqual(metrics.stage_ms["route_optimize"], 0)
        self.assertEqual(metrics.route_distance_before_km, compute_plan_distance_km(original))
        self.assertEqual(metrics.route_distance_after_km, compute_plan_distance_km(result))
        self.assertGreater(metrics.route_saved_km, 0)
        self.assertAlmostEqual(metrics.route_saved_km, metrics.route_distance_before_km - metrics.route_distance_after_km)


class PreviewTests(unittest.IsolatedAsyncioTestCase):
    url = "/api/trip/plans/1234abcd/optimize-route"

    async def asyncSetUp(self):
        self.repo = TripRepository(self.enterContext(temporary_storage()) / "preview.db")
        self.manager = TripTaskManager(self.repo)
        self.enterContext(patch.object(trip, "task_manager", self.manager))
        self.original = plan(day(0, 8, 1))
        self.manager.create_task("1234abcd", request_payload={"language": "zh"})
        self.manager.update_task("1234abcd", status="completed", strict=True,
                                 result=TripPlanResponse(success=True, plan_id="1234abcd", data=self.original))
        self.payload = {"expected_revision": 1, "plan": self.original.model_dump()}
        self.maps = self.enterContext(patch("app.services.domestic_trip_service.DomesticMapClient"))
        self.maps.return_value.__aenter__.return_value.lookup = AsyncMock(return_value=None)
        app = FastAPI()
        app.include_router(trip.router, prefix="/api")
        self.client = await self.enterAsyncContext(
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        )

    async def test_preview_rechecks_schedule_and_budget_without_saving(self):
        self.payload["plan"]["days"][0]["attractions"][0]["ticket_price"] = 88
        response = await self.client.post(self.url, json=self.payload)
        self.assertEqual(response.status_code, 200, response.text)
        preview = TripPlanResponse.model_validate(response.json())
        self.assertEqual((preview.plan_id, preview.revision), ("1234abcd", 1))
        self.assertIn("保存后生效", preview.message)
        self.assertLess(compute_plan_distance_km(preview.data), compute_plan_distance_km(self.original))
        self.assertEqual(preview.data.budget.total, 88)
        self.assertFalse(preview.data.days[0].schedule_stale)
        self.assertIsNotNone(preview.graph_data)
        again = await self.client.post(self.url, json={"plan": preview.data.model_dump(), "expected_revision": 1})
        self.assertIn("无需调整", again.json()["message"])
        saved = self.repo.get_plan_task("1234abcd")["result"]
        self.assertEqual(saved["data"], self.original.model_dump())
        self.assertEqual(len(self.repo.list_revisions("1234abcd")), 1)

    async def test_invalid_missing_and_stale_drafts(self):
        self.assertEqual((await self.client.post(self.url.replace("1234abcd", "missing"), json=self.payload)).status_code, 404)
        stale = dict(self.payload, expected_revision=2)
        self.assertEqual((await self.client.post(self.url, json=stale)).status_code, 409)
        self.payload["plan"]["days"][0]["city"] = "南京"
        self.assertEqual((await self.client.post(self.url, json=self.payload)).status_code, 422)
        self.maps.assert_not_called()

    async def test_concurrent_save_during_schedule_check_returns_conflict(self):
        async def check(draft):
            self.manager.save_plan_revision("1234abcd", TripPlanResponse(
                success=True, plan_id="1234abcd", revision=2, data=self.original))
            return draft

        with patch.object(trip, "check_plan", side_effect=check):
            self.assertEqual((await self.client.post(self.url, json=self.payload)).status_code, 409)


class BenchmarkTests(unittest.TestCase):
    def test_all_offline_scenarios(self):
        previous = os.getenv("APP_DB_PATH")
        report = run_benchmark()
        self.assertEqual(os.getenv("APP_DB_PATH"), previous)
        summary = report["summary"]
        self.assertEqual(summary["total_scenarios"], 12)
        self.assertEqual(len({r["id"] for r in report["scenarios"]}), 12)
        self.assertEqual(summary["passed_scenarios"], 12, [r for r in report["scenarios"] if not r["passed"]])
        for metric in ("json_valid_rate", "evidence_grounded_rate", "conflict_detection_rate", "graphrag_weather_hit_rate"):
            self.assertEqual(summary[metric], 1.0, metric)
        self.assertGreaterEqual(summary["avg_distance_reduction_pct"], 15.0)
        self.assertLess(summary["avg_distance_after_km"], summary["avg_distance_before_km"])
        self.assertIn("12/12", format_markdown_report(json.loads(json.dumps(report))))

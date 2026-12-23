"""Regressions from the paired planner trials. All fixtures run offline."""
import unittest
from unittest.mock import AsyncMock

from app.services.decisions import ensure_visits
from app.services.timeline import build_timeline
from app.planner.route_optimizer import optimize_plan_routes
from test_route_optimizer_and_evals import day, plan


class ConstraintTests(unittest.TestCase):
    def test_evening_not_moved_to_morning(self):
        trip = plan(day(0, 7, 3, 1))
        trip.focus_notes = '一定要去故宫。傍晚想逛热闹的步行街吃小吃。'
        trip.days[0].attractions[-1].name = '王府井步行街'
        new, _ = optimize_plan_routes(trip)
        self.assertEqual(new.days[0].attractions[-1].name, '王府井步行街')
        self.assertFalse(new.days[0].attractions[-1].locked)
        build_timeline(new.days[0], [10] * 3, 20, 20)
        self.assertIn("preference_window", [w.code for w in new.days[0].warnings])

    def test_order_and_lock(self):
        trip = plan(day(1, 4, 0, 2, locks=(1,)))
        trip.focus_notes = '先乘竹筏再散步'
        stops = trip.days[0].attractions
        stops[0].description = '沿河散步'
        stops[3].description = '乘竹筏游览'
        ensure_visits(trip, initial=True)
        new, _ = optimize_plan_routes(trip)
        ids = [s.visit_id for s in new.days[0].attractions]
        self.assertLess(ids.index("v4"), ids.index("v1"))
        self.assertEqual(ids[1], "v2")

    def test_no_blind_time_assignment(self):
        trip = plan(day(0, 4, 1))
        trip.focus_notes = '晚上回酒店，不去夜市'
        new, _ = optimize_plan_routes(trip)
        self.assertFalse(any(a.visit_window for a in new.days[0].attractions))

    def test_range_and_comma_dependency(self):
        trip = plan(day(0, 6, 1))
        trip.focus_notes = "先逛古街，再去茶馆。17:00至19:00希望去茶馆"
        a, _, b = trip.days[0].attractions
        a.name, b.name = "茶馆", "古街"
        new, _ = optimize_plan_routes(trip)
        ordered = new.days[0].attractions
        self.assertEqual(ordered[-1].name, "茶馆")
        self.assertEqual(ordered[-1].follows, [b.visit_id or "v3"])
        self.assertEqual((ordered[-1].visit_window.earliest, ordered[-1].visit_window.latest),
                         (17 * 60, 19 * 60))

    def test_disjoint_confirmed_opening_hours(self):
        trip = plan(day(0, 4))
        for a, hours in zip(trip.days[0].attractions, ("14:00-18:00", "09:00-12:00")):
            a.opening_hours.status = "available"
            a.opening_hours.weekly_text = hours
        new, _ = optimize_plan_routes(trip)
        self.assertEqual(new.days[0].attractions[0].name, "站点4")

    def test_unknown_time_not_confirmed(self):
        trip = plan(day(0, 1))
        trip.focus_notes = '下午去自然博物馆'
        trip.days[0].attractions[1].name = '自然博物馆'
        new, _ = optimize_plan_routes(trip)
        build_timeline(new.days[0], [None], 10, 10)
        self.assertIn("preference_unknown", [w.code for w in new.days[0].warnings])


class VerificationTests(unittest.IsolatedAsyncioTestCase):
    async def test_reuse_only_matching_map_coordinates(self):
        from app.services.domestic_trip_service import check_day
        from app.models.schemas import SourceReference
        from test_domestic_planning import FakeMaps
        maps = FakeMaps()
        maps.lookup = AsyncMock(return_value=None)
        maps.travel = AsyncMock(return_value=6)
        item = day(1, 1.5, 7)
        item.requested_transport = "自驾"
        item.transportation = "自驾到景区，园内步行"
        for i, s in enumerate(item.attractions):
            s.poi_id = f"B123456{i}"
            s.sources = [SourceReference(kind="amap", title=s.name,
                url=f"https://www.amap.com/detail/{s.poi_id}", fetched_at="2026-01-01")]
        checked = await check_day(item, "北京", maps, verify_geo=False)
        self.assertEqual(checked.timeline.travel_minutes, 12)
        self.assertEqual([s.leg_mode for s in checked.attractions], ["", "步行", "自驾"])
        self.assertEqual(checked.timeline.status, "WARN_UNVERIFIED")
        item.attractions[-1].poi_id = "other"
        checked = await check_day(item, "北京", maps, verify_geo=False)
        self.assertIsNone(checked.timeline.travel_minutes)

    async def test_ambiguous_hub_not_guessed(self):
        from app.services.domestic_trip_service import check_day
        from test_domestic_planning import FakeMaps
        maps = FakeMaps()
        maps.anchor = AsyncMock(return_value=None)
        item = day(1)
        item.start_anchor = "天府机场/成都东站（按实际抵达）"
        checked = await check_day(item, "成都", maps, verify_geo=False)
        maps.anchor.assert_not_called()
        self.assertIsNone(checked.timeline.inbound_minutes)
        self.assertIn('origin_unknown', [w.code for w in checked.warnings])

    async def test_detail_cache_and_mismatched_id(self):
        from app.services.domestic_trip_service import DomesticMapClient, match_poi
        poi = {"name":"故宫", "id":"B123456", "location":"116.31,39.9"}
        a = day(1).attractions[0]
        a.name, a.poi_id = poi["name"], poi["id"]
        async with DomesticMapClient(api_key="") as maps:
            maps._get = AsyncMock(return_value={"pois":[poi]})
            self.assertEqual(await maps.lookup(a, "北京"), poi)
            self.assertEqual(await maps.lookup(a, "北京"), poi)
            self.assertEqual(maps._get.await_count, 1)
            self.assertEqual(maps._get.await_args.args[0], "v5/place/detail")
            self.assertIsNone(match_poi(a, [dict(poi, id="B654321")]))


class ExperienceTests(unittest.TestCase):
    def test_service_and_exclusion(self):
        from types import SimpleNamespace
        from app.planner.candidates import is_attraction_poi
        from app.planner.critic import _excluded
        brief = SimpleNamespace(exclusions=["丽江"])
        self.assertIsNone(_excluded("避免绕行丽江", brief))
        self.assertEqual(_excluded("避免绕行丽江，但下午去丽江", brief), "丽江")
        self.assertFalse(is_attraction_poi("吐鲁番服务区(连霍高速连云港方向)"))
        self.assertFalse(is_attraction_poi("乌鲁木齐站北广场"))

    def test_alternative_and_rejected_activities(self):
        from app.planner.experience import gaps
        trip = plan(day(1))
        trip.days[0].attractions[0].description = "在古寨喝早茶，沿茶林步道慢走，不乘竹筏"
        self.assertEqual(gaps(trip, "古茶林徒步，去古寨喝茶，希望乘竹筏"), ["乘竹筏"])
        self.assertFalse(gaps(trip, "不想乘竹筏"))

    def test_evidence_merge_and_lineage(self):
        from app.planner.candidates import CandidateRegistry
        from app.planner.assembler import candidate_stop
        from app.planner.experience import record_outcome
        from app.planner.pipeline import PlanningMetrics
        registry = CandidateRegistry()
        trip = plan(day(1))
        item = registry.register_evidence("市区", "河湾", dict(channels=["guide"],
            location=trip.days[0].attractions[0].location))
        registry.register_evidence("市区", "河湾", dict(experience="乘竹筏", channels=["graph_ranked"]))
        registry.register_evidence("市区", "河湾", dict(channels=["grounded_map"], poi_id="id1234"))
        self.assertEqual(item.experience, "乘竹筏")
        trip.days[0].attractions[0] = candidate_stop(item)
        ensure_visits(trip, initial=True)
        metrics = PlanningMetrics(draft_ids=[item.candidate_id])
        record_outcome(trip, registry, metrics)
        self.assertEqual(metrics.candidate_trace[0]["channels"], ["guide", "graph_ranked", "grounded_map"])
        self.assertEqual(metrics.candidate_trace[0]["visits"], ["v1"])
        self.assertTrue(metrics.candidate_trace[0]["drafted"])

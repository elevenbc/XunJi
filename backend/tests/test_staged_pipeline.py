"""P1 contracts. Provider doubles, temporary SQLite and no external sockets."""

import asyncio
import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.knowledge_graph.retriever import retrieve_city_subgraph
from app.models.schemas import Location, WeatherInfo
from app.planner.assembler import PlanDraft, assemble_trip_plan
from app.planner.candidates import CandidateRegistry, POICandidate
from app.planner.critic import apply_patches, check_plan_violations, quick_repair
from app.planner.intent import build_rule_brief
from app.planner.pipeline import DomesticTripPlanner
from app.planner.prompts import (DEEP_SCENIC_MODULE, REGIONAL_DRIVING_MODULE, SEASONAL_WINTER_MODULE,
                                 URBAN_TRANSIT_MODULE, build_draft_system_prompt)
from app.planner.skeleton import parse_skeleton
from app.services.domestic_trip_service import recalculate_budget
from app.services.llm_service import LLMResponse
from evals.runner import _isolated, run_benchmark
from evals.scenarios import STAGED_SCENARIOS, HUB
from evals.staged import StagedMaps, StagedModel, run_staged
from test_planner_pipeline import request, response


class ModelTests(unittest.TestCase):
    def setUp(self):
        self.req = STAGED_SCENARIOS[1].request()
        self.brief = build_rule_brief(self.req)
        self.raw = {"days": [dict(day_index=i, city="北京", zone="东城", date=STAGED_SCENARIOS[1].date_at(i),
                                 start_anchor="未核实起点", end_anchor="未核实终点") for i in range(2)]}
        self.route = self.parse()
        self.registry = CandidateRegistry()
        for i, (name, role) in enumerate([("故宫", "attraction"), ("景山公园", "attraction"), ("东城酒店", "hotel"),
                                           ("东城餐厅", "meal"), ("天坛公园", "attraction")]):
            self.registry.register(POICandidate(name, "北京", role=role, poi_id=f"id{i}", address="东城路",
                location=Location(longitude=116.4, latitude=39.9), sources=[dict(
                    kind="amap", title=name, url=f"https://www.amap.com/detail/id{i}", fetched_at="2026-10-01")]))
        self.draft = dict(days=[dict(day_index=i, stops=[{"candidate_id": "P001", "name": "虚构"}],
                                     hotel_id="H001", meals=[{"candidate_id": "M001", "type": "lunch"}]) for i in range(2)])
        self.plan = self.assemble()
        self.patch = dict(day_index=1, operation="replace_stop", old_name_or_id="P001",
                          new_candidate_id="P002", reason_code="DUPLICATE_STOP")

    def parse(self):
        return parse_skeleton(json.dumps(self.raw), self.req, self.brief)

    def assemble(self, forecasts=None):
        return assemble_trip_plan(self.draft, self.req, self.brief, self.route, self.registry, forecasts or {})

    def issues(self, plan):
        return check_plan_violations(plan, self.req, self.brief, self.route, self.registry)

    def apply(self, *changes):
        return apply_patches(self.plan, {"patches": changes}, self.req, self.brief, self.route, self.registry)

    def test_day_sequence_hubs_and_legacy_detection(self):
        self.assertEqual(self.route.days[0].start_anchor, "北京南站")
        self.assertEqual(self.route.days[-1].end_anchor, "北京南站")
        self.assertEqual(self.route.days[1].start_anchor, self.route.days[0].overnight_zone)
        self.assertEqual(parse_skeleton(response("北京"), request("北京"), self.brief).days[0].attractions[0].name, "公园")
        self.raw["days"][1]["date"] = self.req.start_date
        with self.assertRaises(ValueError):
            self.parse()
        self.raw["days"].pop()
        with self.assertRaises(ValueError):
            self.parse()

    def test_prompt_composition(self):
        urban = build_draft_system_prompt(self.brief)
        self.assertIn(URBAN_TRANSIT_MODULE, urban)
        self.assertNotIn(SEASONAL_WINTER_MODULE, urban)
        self.assertNotIn(REGIONAL_DRIVING_MODULE, urban)
        self.assertIn(DEEP_SCENIC_MODULE, build_draft_system_prompt(self.brief, multi_day_scenic=True))
        winter = build_draft_system_prompt(build_rule_brief(STAGED_SCENARIOS[0].request()))
        for fragment in (REGIONAL_DRIVING_MODULE, SEASONAL_WINTER_MODULE, DEEP_SCENIC_MODULE,
                         "candidate_id", "40~90", "4. 预约、门票与避坑"):
            self.assertIn(fragment, winter)
        self.assertNotIn(URBAN_TRANSIT_MODULE, winter)

    def test_id_evidence_priority_and_empty_final_night(self):
        d = self.plan.days[0]
        for item, name in zip([d.attractions[0], d.hotel, d.meals[0]], ["故宫", "东城酒店", "东城餐厅"]):
            self.assertEqual((item.name, item.address, item.location.longitude), (name, "东城路", 116.4))
            self.assertTrue(item.sources[0].url.endswith(item.poi_id))
        self.assertIsNone(self.plan.days[1].hotel)
        self.assertEqual(self.plan.days[1].date, self.req.end_date)

    def test_name_fallback_full_draft_and_forged_coordinates(self):
        self.draft = self.plan.model_dump()
        day = self.draft["days"][0]
        day.update(city="外地", date="2000-01-01")
        day["attractions"] = [dict(name="故宫景区", poi_id="fake", sources=[{}], location=dict(longitude=1, latitude=1)),
                              dict(candidate_id="P999", name="不存在", poi_id="fake")]
        self.draft["weather_info"] = [dict(date=self.req.end_date, day_weather="虚构")]
        self.assertEqual(PlanDraft.model_validate(self.draft).days[0].hotel_name, "东城酒店")
        result = self.assemble()
        self.assertNotIn("fake", result.model_dump_json())
        self.assertEqual(result.days[0].city, "北京")
        self.assertEqual(result.days[0].date, self.req.start_date)
        self.assertEqual([s.poi_id for s in result.days[0].attractions], ["id0"])
        self.assertEqual(result.weather_info, [])

    def test_unknown_and_foreign_candidates_never_get_map_coordinates(self):
        self.registry.register(POICandidate("境外", "北京", location=Location(longitude=1, latitude=1)))
        self.draft["days"][0]["stops"] = [dict(name="境外", candidate_id="P004"), dict(candidate_id="H001")]
        self.assertFalse(self.assemble().days[0].attractions)

    def test_weather_and_tradeoffs(self):
        self.route.tradeoffs = ["远途改日"]
        self.draft.update(tradeoffs=["远途改日", "冬季绕行"], overall_suggestions="冬季绕行")
        result = self.assemble({"北京市": [WeatherInfo(city="北京市", date=self.req.start_date),
                                        WeatherInfo(date="2028-01-01")], "西安": [WeatherInfo(date=self.req.end_date)]})
        self.assertEqual([w.date for w in result.weather_info], [self.req.start_date])
        self.assertEqual(result.overall_suggestions, "远途改日\n冬季绕行")
        self.assertEqual(result.planning_brief["tradeoffs"], ["远途改日", "冬季绕行"])

    def test_cross_city_hotel_id_cannot_override_the_base(self):
        self.registry.register(POICandidate("杭州酒店", "杭州", role="hotel",
            location=Location(longitude=120.15, latitude=30.25), zones=["西湖"]))
        self.draft["days"][0].update(hotel_id="H002", hotel_cost=999)
        self.req.accommodation = "经济型酒店"
        hotel = self.assemble().days[0].hotel
        self.assertEqual((hotel.name, hotel.estimated_cost), ("东城酒店", 200))

    def test_missing_hotel_quote_uses_request_tier_once_per_night(self):
        for tier, expected in (("经济型民宿", 200), ("舒适型酒店", 400), ("高端酒店", 800),
                               ("豪华型酒店", 800), ("特色民宿", 300)):
            with self.subTest(tier=tier):
                self.req.accommodation = tier
                self.draft["days"][0].update(hotel_id=None, hotel_cost=0)
                trip = self.assemble()
                recalculate_budget(trip)
                self.assertEqual(trip.days[0].hotel.estimated_cost, expected)
                self.assertIsNone(trip.days[-1].hotel)
                self.assertEqual((trip.budget.total_hotels, trip.budget.total), (expected, expected))

    def test_budget_preserves_quotes_and_manual_edits(self):
        self.draft["days"][0]["hotel_cost"] = 278.5
        trip = self.assemble()
        recalculate_budget(trip, accommodation="经济型酒店")
        self.assertEqual(trip.budget.total_hotels, 278.5)
        trip.days[0].hotel.estimated_cost = 0
        recalculate_budget(trip)
        self.assertEqual(trip.budget.total_hotels, 0)
        recalculate_budget(trip, accommodation="舒适型酒店")
        self.assertEqual(trip.budget.total_hotels, 400)

    def test_missing_draft_day_and_duplicate_index_are_rejected(self):
        self.draft["days"][1]["day_index"] = 0
        with self.assertRaises(ValueError):
            self.assemble()
        self.draft["days"].pop()
        with self.assertRaises(ValueError):
            self.assemble()

    def test_checker_and_quick_repair(self):
        self.brief.exclusions = ["购物"]
        self.brief.priority_spots = ["长城"]
        first = self.plan.days[0]
        first.hotel = None
        first.date = self.req.end_date
        first.attractions.append(first.attractions[0].model_copy(update={
            "name": "购物商场", "poi_id": "bad", "location": Location(longitude=0, latitude=1)}))
        self.assertEqual({v.code for v in self.issues(self.plan)}, {
            "JUNK_POI", "INVALID_DAYS", "MISSING_OVERNIGHT", "EXCLUSION_VIOLATED",
            "MISSING_COORDS", "UNADDRESSED_FOCUS", "DUPLICATE_STOP"})
        quick_repair(self.plan, self.brief, self.registry)
        self.assertIn("北京", first.accommodation)
        self.assertEqual(first.attractions[1].name, "景山公园")
        self.plan.overall_suggestions = "长城车程过长，改日再去。"
        self.assertEqual({v.code for v in self.issues(self.plan)}, {"INVALID_DAYS", "DUPLICATE_STOP"})

    def test_replace_and_reject_non_improving_or_invalid_patch_batch(self):
        original = self.plan.model_dump()
        for changes in ([dict(self.patch, new_candidate_id="H001")], [dict(self.patch, new_candidate_id="P999")],
                        [dict(self.patch, new_candidate_id="P001")], [self.patch, dict(self.patch, day_index=-1)],
                        [self.patch, dict(self.patch, day_index=0, new_candidate_id="P002")],
                        [dict(self.patch, operation="add_stop")], [dict(self.patch, reason_code="UNKNOWN")]):
            self.assertIs(self.apply(*changes), self.plan)
        result = self.apply(self.patch)
        self.assertFalse(self.issues(result))
        self.assertEqual(result.days[1].attractions[0].sources[0].title, "景山公园")
        self.assertEqual(self.plan.model_dump(), original)
        self.plan.days[1].attractions[0].locked = True
        self.assertIs(self.apply(self.patch), self.plan)

    def test_add_and_remove(self):
        self.brief.priority_spots = ["景山公园"]
        add = dict(day_index=0, operation="add_stop", new_candidate_id="P002", reason_code="UNADDRESSED_FOCUS")
        remove = dict(self.patch, operation="remove_stop", new_candidate_id=None)
        result = self.apply(add, remove)
        self.assertFalse(self.issues(result))
        self.assertEqual(result.days[0].attractions[-1].name, "景山公园")
        self.assertEqual(result.days[1].end_anchor, "北京南站")

    def test_graph_snow_free_text_and_preference(self):
        with _isolated() as repo:
            repo.save_ingestion("新疆", [], [
                dict(city="新疆", name="高山滑雪场", longitude=88, latitude=47),
                dict(city="新疆", name="室内博物馆", longitude=81, latitude=44),
            ], [("高山滑雪场", "室内博物馆", "guide")])
            for options in ({"preferences": ["滑雪"]}, {"free_text": "冰雪赏雪"}):
                snowy = retrieve_city_subgraph("新疆", weather_forecasts=["小雪"], repository=repo, **options)
                clear = retrieve_city_subgraph("新疆", weather_forecasts=["晴"], repository=repo, **options)
                self.assertEqual(snowy.selected_pois, clear.selected_pois)
                self.assertIn("同篇攻略共现", snowy.prompt_text)
                self.assertNotIn("顺路", snowy.prompt_text)
            rain = retrieve_city_subgraph("新疆", preferences=["滑雪"], weather_forecasts=["雷雨"], repository=repo)
            self.assertIn("室内", rain.weather_guidance)


class PipelineTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.repo = self.enterContext(_isolated())
        self.enterContext(patch("app.services.xhs_service.search_xhs_attractions", return_value="离线攻略"))

    async def test_loop_route_recall_and_cost(self):
        case = STAGED_SCENARIOS[0]
        plan, metrics, model, maps = await run_staged(case, self.repo)
        self.assertEqual((plan.days[0].start_anchor, plan.days[-1].end_anchor), (HUB, HUB))
        self.assertEqual(metrics.verified_legs, 9)
        self.assertEqual(metrics.total_tokens, 100)
        self.assertEqual(metrics.stage_tokens["skeleton"], 50)
        self.assertEqual(metrics.stage_tokens["draft"], 50)
        self.assertIn("455分钟", plan.days[1].transfer_info)
        self.assertTrue(all(d.hotel and d.hotel.sources for d in plan.days[:-1]))
        self.assertIsNone(plan.days[-1].hotel)
        self.assertEqual(len(plan.weather_info), 4)
        self.assertEqual(maps.peak, 6)
        self.assertEqual(len(maps.edges), len(set(maps.edges)))
        self.assertEqual(plan.budget.total_hotels, 300 * (len(plan.days) - 1))
        self.assertEqual(metrics.budget_total, plan.budget.total_hotels + sum(len(day.meals)*20 for day in plan.days))
        self.assertIn("喀纳斯月亮湾", model.prompts[1])
        self.assertFalse(metrics.critic_triggered)
        self.assertEqual(metrics.violations_after, 0)

    async def test_truncated_critic_cannot_commit_a_partial_batch(self):
        case = STAGED_SCENARIOS[1]

        class BrokenCritic(StagedModel):
            async def ainvoke(self, messages, **kwargs):
                reply = await super().ainvoke(messages, **kwargs)
                if len(self.prompts) == 3:
                    reply.content = reply.content[:-2]
                return reply

        model = BrokenCritic(case)
        planner = DomesticTripPlanner(model, StagedMaps(case), self.repo)
        plan = await planner.plan_trip(case.request())
        self.assertEqual(len(model.prompts), 3)
        self.assertEqual(plan.days[1].attractions[0].name, "故宫博物院")
        self.assertEqual(planner.last_metrics.violation_codes, ["DUPLICATE_STOP"])
        self.assertEqual(planner.last_metrics.critic_fixes, 0)

    async def test_empty_recall_is_explicit_and_saveable(self):
        case = STAGED_SCENARIOS[1]
        model = StagedModel(case)
        skeleton = await model.ainvoke([{"content": ""}])
        raw = json.dumps({"days": [dict(day_index=i, stops=[dict(candidate_id="P666")]) for i in range(2)]})
        llm = SimpleNamespace(ainvoke=AsyncMock(side_effect=[skeleton, LLMResponse(raw)]))
        planner = DomesticTripPlanner(llm, StagedMaps(case), self.repo)
        plan = await planner.plan_trip(case.request())
        self.assertEqual(plan.days[0].day_type, "rest")
        self.assertIn("没有可核验", plan.overall_suggestions)
        self.assertFalse(plan.days[0].attractions)

    async def test_critic_gate_and_progress(self):
        case = STAGED_SCENARIOS[1]
        for timeout, expected in (("14", False), ("30", True)):
            events = []
            model = StagedModel(case)
            planner = DomesticTripPlanner(model, StagedMaps(case), self.repo)
            with patch.dict(os.environ, TRIP_PLANNER_TIMEOUT=timeout):
                plan = await planner.plan_trip(case.request(), lambda stage, msg, pct: events.append((stage, pct)))
            self.assertEqual(len(model.prompts), 2+int(expected))
            self.assertEqual(planner.last_metrics.critic_triggered, expected)
            self.assertEqual(planner.last_metrics.critic_fixes, int(expected))
            self.assertEqual(plan.days[1].end_anchor, "北京南站")
            self.assertEqual([v for _, v in events], sorted(v for _, v in events))
            self.assertTrue({"intent_analysis", "route_skeleton", "accommodation_search", "plan_repair"}
                            <= {k for k, _ in events})

    async def test_deadline_includes_collection(self):
        async def hang(*args, **kwargs):
            await asyncio.Event().wait()
        maps = SimpleNamespace(aget_weather=hang, asearch_poi=hang)
        llm = SimpleNamespace(ainvoke=AsyncMock())
        planner = DomesticTripPlanner(llm, maps, self.repo)
        with patch.dict(os.environ, TRIP_PLANNER_TIMEOUT="0.08"), self.assertRaises(TimeoutError):
            await planner.plan_trip(request("北京"))
        llm.ainvoke.assert_not_called()
        self.assertIn("collect", planner.last_metrics.stage_ms)

    async def test_concurrent_metrics_are_request_scoped(self):
        async def invoke(messages, **kwargs):
            city = "北京" if "北京" in messages[-1]["content"] else "天津"
            return LLMResponse(response(city), total_tokens=1 if city == "北京" else 2)
        planner = DomesticTripPlanner(SimpleNamespace(ainvoke=invoke), StagedMaps(STAGED_SCENARIOS[1]), self.repo)
        done = asyncio.Event()
        async def run(city):
            await planner.plan_trip(request(city))
            if city == "北京":
                await done.wait()
            else:
                done.set()
            return planner.last_metrics.total_tokens
        self.assertEqual(await asyncio.gather(run("北京"), run("天津")), [1, 2])


class BenchmarkTests(unittest.TestCase):
    def test_all_staged_scenarios(self):
        report = run_benchmark(include_staged=True)
        summary = report["summary"]
        self.assertEqual(summary["passed_scenarios"], 15, [r for r in report["scenarios"] if not r["passed"]])
        for key in ("endpoint_satisfaction_rate", "focus_coverage_rate", "critic_success_rate"):
            self.assertEqual(summary[key], 1)
        self.assertEqual(summary["junk_poi_rate"] + summary["duplicate_stop_rate"], 0)

    def test_skeleton_and_intent_handle_dict_cities_and_natural_chinese_prefixes(self):
        from app.models.schemas import TripRequest
        req = TripRequest(
            scope="province", route_mode="regional_loop", city="新疆",
            cities=[{"city": "新疆", "days": 2}], start_date="2026-12-20", end_date="2026-12-21",
            travel_days=2, transportation="自驾", accommodation="舒适型酒店",
            free_text_input="将在乌鲁木齐天山机场为起终点，要玩禾木、喀纳斯，也想体验一下滑雪",
        )
        brief = build_rule_brief(req)
        self.assertEqual(brief.origin_hub, "乌鲁木齐天山机场")
        self.assertEqual(brief.destination_hub, "乌鲁木齐天山机场")
        self.assertNotIn("一下滑雪", brief.requested_spots)
        self.assertIn("滑雪", brief.activities)

        raw = json.dumps({
            "cities": [{"city": "乌鲁木齐", "days": 1}, {"city": "阿勒泰地区", "days": 1}],
            "days": [
                {"day_index": 0, "date": "2026-12-20", "city": "乌鲁木齐", "zone": "乌鲁木齐",
                 "overnight_zone": "布尔津", "day_type": "arrival"},
                {"day_index": 1, "date": "2026-12-21", "city": "阿勒泰地区", "zone": "喀纳斯",
                 "overnight_zone": "", "day_type": "departure"},
            ],
        }, ensure_ascii=False)
        parsed = parse_skeleton(raw, req, brief)
        self.assertEqual(parsed.cities, ["乌鲁木齐", "阿勒泰地区"])
        self.assertEqual(parsed.days[0].start_anchor, "乌鲁木齐天山机场")
        self.assertEqual(parsed.days[-1].end_anchor, "乌鲁木齐天山机场")

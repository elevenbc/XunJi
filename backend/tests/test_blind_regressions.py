"""Stage 2 regressions with synthetic replies only. Never open the evidence databases."""
import asyncio
import json
import os
import unittest
from time import perf_counter
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx

from app.models.schemas import Hotel, Location, VisitWindow
from app.planner.candidates import CandidateRegistry
from app.planner.grounded import MapQueries
from app.planner.pipeline import DomesticTripPlanner, PlanningMetrics
from app.planner.response_parser import repair_json_with_llm
from app.planner.route_optimizer import optimize_plan_routes
from app.planner.skeleton import RouteVerifier
from app.planner.supervisor import Supervisor
from app.planner.visit_constraints import bind_preferences
from app.services.domestic_trip_service import DomesticMapClient, check_day, check_days
from app.services.endpoints import resolve_endpoint, select_endpoint
from app.services.llm_service import DirectOpenAILLM, LLMResponse
from app.services.timeline import minutes
from evals.runner import _isolated
from evals.scenarios import STAGED_SCENARIOS
from evals.staged import StagedMaps, StagedModel
from test_route_optimizer_and_evals import day, plan
from test_supervisor import Maps, review


DISABLED = {"thinking": {"type": "disabled"}}
WALK = "v3/direction/walking"
BUS = "v3/direction/transit/integrated"
EMPTY = {"route": {"transits": []}}
WALK_OK = {"route": {"paths": [{"duration": "121"}]}}


class GenerationTests(unittest.IsolatedAsyncioTestCase):
    async def test_stage_limits_and_disabled_thinking(self):
        with (_isolated() as repo, patch.dict(os.environ, LLM_ENABLE_THINKING=""),
              patch("app.services.xhs_service.search_xhs_attractions", return_value="离线攻略")):
            for case, limits in zip(STAGED_SCENARIOS[:2], ([2048, 8192], [2048, 3500, 2048])):
                model = StagedModel(case)
                model.ainvoke = AsyncMock(wraps=model.ainvoke)
                await DomesticTripPlanner(model, StagedMaps(case), repo).plan_trip(case.request())
                calls = model.ainvoke.await_args_list
                self.assertEqual([c.kwargs["max_tokens"] for c in calls], limits)
                self.assertTrue(all(c.kwargs["extra_body"] == DISABLED for c in calls))

    async def test_repair_budget_and_thinking_opt_in(self):
        model = SimpleNamespace(ainvoke=AsyncMock(return_value=LLMResponse("{}")))
        with patch.dict(os.environ, LLM_ENABLE_THINKING="false"):
            await repair_json_with_llm(model, "{")
            self.assertEqual(model.ainvoke.await_args.kwargs["extra_body"], DISABLED)
            self.assertEqual(model.ainvoke.await_args.kwargs["max_tokens"], 4096)
        with patch.dict(os.environ, LLM_ENABLE_THINKING="true"):
            await repair_json_with_llm(model, "{", request=STAGED_SCENARIOS[0].request())
            self.assertNotIn("extra_body", model.ainvoke.await_args.kwargs)
            self.assertEqual(model.ainvoke.await_args.kwargs["max_tokens"], 8192)
            await DomesticTripPlanner(model, object())._generate([], perf_counter()+60, PlanningMetrics())
            self.assertNotIn("extra_body", model.ainvoke.await_args.kwargs)

    async def test_openai_400_only_strips_thinking(self):
        llm = DirectOpenAILLM("offline", "dummy", "https://mock.invalid/v1", 90)
        self.addAsyncCleanup(llm._async_client.close)
        self.addCleanup(llm._client.close)
        with patch.object(httpx.AsyncHTTPTransport, "handle_async_request", side_effect=[
            httpx.Response(400, json={"error": {"message": "unknown field thinking"}}),
            httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "{}"}}]}),
        ]) as send:
            reply = await llm.ainvoke([], extra_body=DISABLED, max_tokens=3500, response_format={"type": "json_object"})
        self.assertEqual(reply.content, "{}")
        first, second = [json.loads(c.args[0].content) for c in send.await_args_list]
        self.assertEqual(first.pop("thinking"), DISABLED["thinking"])
        self.assertEqual(first, second)
        self.assertEqual(second["max_tokens"], 3500)
        self.assertEqual(second["response_format"]["type"], "json_object")

    def test_sync_compatibility_retry_is_bounded_and_specific(self):
        llm = DirectOpenAILLM.__new__(DirectOpenAILLM)
        llm.model, llm._client = "offline", Mock()
        create = llm._client.chat.completions.create
        create.side_effect = [TypeError("unexpected keyword argument 'extra_body'"), ValueError("second error")]
        with self.assertRaisesRegex(ValueError, "second error"):
            llm.invoke([], extra_body=DISABLED)
        self.assertEqual(create.call_count, 2)
        self.assertNotIn("extra_body", create.call_args.kwargs)
        create.reset_mock()
        create.side_effect = RuntimeError("invalid credentials")
        with self.assertRaises(RuntimeError):
            llm.invoke([], extra_body=DISABLED)
        create.assert_called_once()

    async def test_slow_or_low_budget_draft_is_never_resent(self):
        for available, elapsed in [(28, 1), (120, 80), (160, 90)]:
            with self.subTest(available=available, elapsed=elapsed):
                model = SimpleNamespace(ainvoke=AsyncMock(side_effect=httpx.ReadTimeout("draft")))
                planner = DomesticTripPlanner(model, object())
                metrics = PlanningMetrics()
                with (patch("app.planner.pipeline.perf_counter", side_effect=[0, elapsed]),
                      patch("app.planner.pipeline.asyncio.wait_for", wraps=asyncio.wait_for) as wait,
                      self.assertRaises(httpx.ReadTimeout)):
                    await planner._generate(["draft"], available, metrics, max_tokens=3500)
                self.assertEqual(wait.await_args.args[1], available)
                model.ainvoke.assert_awaited_once()
                self.assertFalse(metrics.fallbacks)

    async def test_empty_generation_does_not_replay_the_prompt(self):
        model = SimpleNamespace(ainvoke=AsyncMock(return_value=LLMResponse("", finish_reason="length")))
        with self.assertRaises(ValueError):
            await DomesticTripPlanner(model, object())._generate([], perf_counter()+120, PlanningMetrics())
        model.ainvoke.assert_awaited_once()


class MapTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.maps = await self.enterAsyncContext(DomesticMapClient(api_key="dummy"))
        self.maps._get = AsyncMock(side_effect=AssertionError("unexpected map query"))
        self.maps.hours_cache = None

    async def test_walking_thresholds_cache_and_actual_mode(self):
        for distance, paths in [(500, [WALK]), (501, [BUS, WALK]), (1000, [BUS, WALK]), (1001, [BUS])]:
            with self.subTest(meters=distance):
                self.maps.route_cache.clear()
                self.maps._get.reset_mock()
                self.maps._get.side_effect = [WALK_OK if path == WALK else EMPTY for path in paths]
                with patch("app.services.domestic_trip_service._distance", return_value=distance):
                    args = ("106.57,29.56", "106.58,29.56", "重庆", "公共交通")
                    self.assertEqual(await self.maps.travel(*args), 3 if WALK in paths else None)
                    self.assertEqual(await self.maps.travel_leg(*args), (3, "步行") if WALK in paths else None)
                self.assertEqual([c.args[0] for c in self.maps._get.await_args_list], paths)

    async def test_midrange_transit_success_or_failed_response_does_not_fall_back(self):
        self.maps._get.side_effect = [{"route": {"transits": [{"duration": "360"}]}}, {},
                                     {"route": {"transits": [{"duration": "?"}]}}]
        for lat, expected in [("29.566", (6, "公共交通")), ("29.567", None), ("29.568", None)]:
            self.assertEqual(await self.maps.travel_leg("106.57,29.56", "106.57,"+lat, "重庆", "公交"), expected)
        self.assertEqual([c.args[0] for c in self.maps._get.await_args_list], [BUS]*3)

    async def test_failed_walk_keeps_downstream_unknown(self):
        self.maps.lookup = Maps().lookup
        self.maps._get.side_effect = [EMPTY, {"route": {"paths": []}}]
        result = await check_day(day(0, 0.8), "北京", self.maps, verify_geo=False)
        self.assertIsNone(result.timeline.travel_minutes)
        self.assertIsNone(result.attractions[1].estimated_arrival)
        self.assertEqual(result.timeline.status, "WARN_UNVERIFIED")
        self.assertEqual(result.attractions[1].leg_mode, "")
        self.assertIn("travel_unknown", {w.code for w in result.warnings})
        self.assertEqual([c.args[0] for c in self.maps._get.await_args_list], [BUS, WALK])

    async def test_short_inbound_walk_and_missing_duration(self):
        self.maps.lookup = Maps().lookup
        self.maps.anchor = AsyncMock(return_value=Location(longitude=116.301, latitude=39.9))
        self.maps._get.side_effect = [WALK_OK, {"route": {"paths": [{}]}}]
        d = day(0)
        d.start_anchor = "景山前街"
        verified = await check_day(d, "北京", self.maps, verify_geo=False)
        self.assertEqual((verified.timeline.inbound_minutes, verified.attractions[0].leg_mode), (3, "步行"))
        self.assertIsNone(await self.maps.travel("116.30,39.90", "116.302,39.9", "北京", "地铁"))
        self.assertIsNone(await self.maps.travel("invalid", "116.302,39.9", "北京", "地铁"))
        self.assertEqual([c.args[0] for c in self.maps._get.await_args_list], [WALK, WALK])

    async def test_chongqing_three_walks_restore_seven_arrivals_and_flag_1019(self):
        trip = plan(day(0, 1, 2, 3, 4, 5, city="重庆"), day(0, 1, 2, 3, city="重庆"))
        points = [
            ("建兴坡大梯道", 106.548454, 29.551340), ("洪崖洞夜景观景台", 106.579169, 29.562321),
            ("洪崖洞民俗风貌区", 106.579027, 29.562204), ("解放碑步行街", 106.575329, 29.557253),
            ("重庆十八梯传统风貌区", 106.573042, 29.551015), ("山城步道", 106.566712, 29.550481),
            ("魁星楼", 106.573618, 29.560258), ("戴家巷崖壁步道", 106.576617, 29.561696),
            ("两江小渡", 106.576551, 29.562407), ("江北嘴江滩公园", 106.575640, 29.567497),
        ]
        for stop, (name, x, y) in zip([s for d in trip.days for s in d.attractions], points, strict=True):
            stop.name, stop.location = name, Location(longitude=x, latitude=y)
        trip.days[0].attractions[1].description = "18:00左右到洪崖洞夜景观景台，等吊脚楼亮灯后拍两江夜景。"
        bind_preferences(trip)
        self.maps.lookup = Maps({"两江小渡": ""}).lookup
        self.maps._get.side_effect = lambda path, params: WALK_OK if path == WALK else {
            "route": {"transits": [{"duration": "2040"}]}}
        first, second = (await check_days(trip, [0, 1], self.maps, verify_geo=False)).days
        self.assertEqual([c.args[0] for c in self.maps._get.await_args_list].count(WALK), 3)
        self.assertEqual(self.maps._get.await_count, 8)
        for stop in (first.attractions[2], second.attractions[1], second.attractions[2]):
            self.assertEqual((stop.leg_mode, stop.travel_minutes), ("步行", 3))
        self.assertTrue(all(s.estimated_arrival for s in first.attractions[2:] + second.attractions[1:]))
        self.assertEqual(first.attractions[1].estimated_arrival, "10:19")
        self.assertEqual(first.attractions[1].leg_mode, "公共交通")
        self.assertIn(("description_time_unknown", 1), {(w.code, w.attraction_index) for w in first.warnings})
        self.assertIn("hours_unknown", {w.code for w in second.warnings})
        self.assertEqual([d.timeline.status for d in (first, second)], ["WARN_UNVERIFIED"]*2)

    async def test_hangzhou_stay_and_next_morning_use_one_hotel(self):
        trip = plan(day(0, city="杭州"), day(1, city="杭州"))
        evening, morning = trip.days
        evening.hotel = Hotel(name="巫巫方公寓(四条巷分店)", poi_id="hotel",
                              location=Location(longitude=120.16, latitude=30.25))
        evening.end_anchor = "西湖湖滨/南山路住宿片区"
        evening.overnight_zone = morning.start_anchor = "西湖湖滨或南山路片区"
        a, b = (await check_days(trip, [0, 1], Maps(), verify_geo=False)).days
        for endpoint in (a.timeline.destination, b.timeline.origin):
            self.assertEqual((endpoint.reason, endpoint.poi_id, endpoint.travel_status),
                             ("selected_hotel", "hotel", "verified"))
        self.assertEqual((a.timeline.outbound_minutes, b.timeline.inbound_minutes), (10, 10))

    def test_stay_alias_requires_every_area_and_no_actual_choice(self):
        hotel = Hotel(name="湖滨酒店", address="南山路", location=Location(longitude=120.16, latitude=30.25))
        for sep in ("/", "／", "或", "、"):
            ep, _ = select_endpoint("湖滨"+sep+"南山路住宿片区", "杭州", hotel, "")
            self.assertEqual(ep.reason, "selected_hotel")
        for name in ("机场或火车站", "A酒店或B酒店", "待定", "湖滨/南山路住宿片区（二选一）",
                     "湖滨/南山路住宿待定", "湖滨/异地住宿片区"):
            with self.subTest(name=name):
                ep, _ = select_endpoint(name, "杭州", hotel, name if "异地" not in name else "湖滨")
                self.assertEqual(ep.reason, "choose_endpoint")
                self.assertIsNone(ep.location)

    async def test_xian_uniquely_named_airport_with_geographic_guard(self):
        self.maps.route_mode = "urban"
        name = "西安咸阳国际机场"
        local = dict(id="bus", name=name+"钟楼城市候机楼", cityname="西安市", pname="陕西省",
                     typecode="150100", location="108.945841,34.257670")
        airport = dict(local, id="airport", name=name, cityname="咸阳市", location="108.75,34.44")
        for rows, accepted in [([local, airport], True), ([airport, dict(airport, id="other")], False),
                               ([local], False), ([dict(airport, pname="山西省")], False),
                               ([dict(airport, location="116.4,39.9")], False)]:
            with self.subTest(rows=rows):
                self.maps.hubs.clear()
                self.maps._get.reset_mock()
                self.maps._get.side_effect = [{"pois": [local]}, {"pois": rows}]
                ep = await resolve_endpoint(name, "西安", None, "", self.maps, source="form")
                self.assertEqual([c.args[1]["city_limit"] for c in self.maps._get.await_args_list], ["true", "false"])
                self.assertEqual(ep.status, "verified" if accepted else "pending")
                self.assertEqual(ep.poi_id, "airport" if accepted else "")
                if not accepted:
                    self.assertIsNone(ep.location)

    async def test_short_station_and_locally_ambiguous_hubs_never_broaden(self):
        row = dict(name="西安咸阳国际机场", cityname="西安市", id="1", location="108.9,34.25")
        self.maps._get.side_effect = [{"pois": []}, {"pois": [row, dict(row, id="2")]}]
        for name in ("西安北站", row["name"]):
            self.assertIsNone((await self.maps.transport_poi(name, "西安"))[1])
        self.assertEqual([c.args[1]["city_limit"] for c in self.maps._get.await_args_list], ["true", "true"])

    async def test_hub_cannot_use_its_own_rough_location_as_city_evidence(self):
        name = "西安咸阳国际机场"
        airport = dict(id="A", name=name, cityname="咸阳市", location="108.75,34.44")
        self.maps.anchors[name, "西安"] = Location(longitude=108.75, latitude=34.44)
        self.maps._get.side_effect = [{"pois": []}, {"pois": [airport]}]*2
        self.assertIsNone((await self.maps.transport_poi(name, "西安"))[1])
        self.maps.hubs.clear()
        self.maps.anchors["西安市", "西安"] = Location(longitude=108.95, latitude=34.26)
        self.assertEqual((await self.maps.transport_poi(name, "西安"))[0], "A")

    async def test_geocode_filters_experience_fragments_only(self):
        service = SimpleNamespace(ageocode=AsyncMock(return_value="point"))
        queries = MapQueries(service, perf_counter()+30)
        for term in ("适合", "周末", "傍晚", "带长辈轻松", "清晨", "下午", "节奏别太赶", "大熊猫",
                     "地道火锅", "老茶馆喝茶", "室内博物馆或喝茶慢游", "川西雪山或自然风景", "成都市区取车点"):
            self.assertIsNone(await queries.call("ageocode", term, "成都"))
            self.assertIsNone(await self.maps.anchor(term, "成都"))
        service.ageocode.assert_not_awaited()
        self.maps._get.assert_not_awaited()
        for name in ("大唐不夜城", "西湖", "成都大熊猫繁育研究基地", "周末公园", "山城步道"):
            self.assertEqual(await queries.call("ageocode", name, "成都"), "point")
        self.assertEqual(service.ageocode.await_count, 5)

    async def test_geocode_uses_complete_proper_name_from_notes(self):
        service = SimpleNamespace(ageocode=AsyncMock(return_value=None))
        brief = SimpleNamespace(travel_mode="公共交通", origin_hub="", destination_hub="")
        request = SimpleNamespace(free_text_input="傍晚逛大唐不夜城看夜景")
        verifier = RouteVerifier(MapQueries(service, perf_counter()+30), CandidateRegistry(), request, brief)
        await verifier._locate("大唐", "西安")
        service.ageocode.assert_awaited_once_with("大唐不夜城", "西安")


class VisitTests(unittest.IsolatedAsyncioTestCase):
    def test_visit_actions_and_existing_periods(self):
        for text, label in [("观景台建议 18:00 左右抵达", "18:00"), ("约 18：00 前往", "18：00"),
                            ("建议18:00抵达避开高峰", "18:00"),
                            ("建议 18:00 入园", "18:00"), ("适合傍晚抵达", "傍晚"),
                            ("沿江散步，建议夜间游览", "夜间"), ("清晨看熊猫", "清晨")]:
            with self.subTest(text=text):
                trip = plan(day(0))
                stop = trip.days[0].attractions[0]
                stop.description = text
                bind_preferences(trip)
                self.assertEqual((stop.visit_window.label, stop.visit_window.explicit), (label, False))
                if label.startswith("18"):
                    self.assertEqual((stop.visit_window.earliest, stop.visit_window.latest), (1050, 1110))

    def test_background_hours_lighting_and_negative_advice_are_not_visits(self):
        for text in ("避开 12:30 高峰", "18:30 亮灯", "17:00 停止入园", "09:00-18:00 开放",
                     "不要在18:00前往", "请勿在18:00游览", "建议避开12:30入园高峰", "晚上18:30亮灯", "下午17:00停止入园",
                     "09:00 到 18:00 游览开放区", "最晚17:00入园", "17:00入园截止", "不建议傍晚抵达"):
            with self.subTest(text=text):
                trip = plan(day(0, 1, city="上海"))
                for s, name in zip(trip.days[0].attractions, ("上海海洋水族馆", "外滩")):
                    s.description, s.name = text, name
                bind_preferences(trip)
                self.assertFalse(any(s.visit_window for s in trip.days[0].attractions))

    def test_explicit_window_wins_and_night_market_still_binds(self):
        trip = plan(day(0, 1))
        first, second = trip.days[0].attractions
        first.visit_window = VisitWindow(label="上午", earliest=360, latest=719)
        first.description, second.name = "建议18:00前往", "小吃夜市"
        bind_preferences(trip)
        self.assertTrue(first.visit_window.explicit)
        self.assertEqual((first.visit_window.label, second.visit_window.label), ("上午", "晚上"))

    async def test_flexible_hongyadong_visit_aligns_without_shortening(self):
        trip = plan(day(0, 1, 2, 3, city="重庆"))
        d = trip.days[0]
        d.flexible_start = True
        for s in d.attractions:
            s.visit_duration = 120
        stop = d.attractions[1]
        stop.name, stop.description = "洪崖洞夜景观景台", "建议 18:00 左右抵达"
        draft, _ = optimize_plan_routes(trip)
        final = (await Supervisor().run(review(draft), Maps(travel=15))).days[0]
        self.assertCountEqual([(s.name, s.visit_duration) for s in final.attractions],
                              [(s.name, s.visit_duration) for s in d.attractions])
        self.assertEqual(final.attractions[-1].name, stop.name)
        self.assertFalse(final.attractions[-1].visit_window.explicit)
        self.assertIn(minutes(final.attractions[-1].estimated_arrival), range(1050, 1111))
        self.assertEqual(final.timeline.status, "PASS")

    def test_disjoint_evening_visits_follow_clock_order(self):
        trip = plan(day(0, 1, city="重庆"))
        first, second = trip.days[0].attractions
        first.description = "18:00左右到洪崖洞夜景观景台"
        second.description = "16:30前后进入洪崖洞民俗风貌区"
        ordered, _ = optimize_plan_routes(trip)
        self.assertEqual([s.visit_window.label for s in ordered.days[0].attractions], ["16:30", "18:00"])

    def test_dict_tradeoffs_and_notes_are_normalized(self):
        from app.planner.assembler import PlanDraft
        from app.planner.skeleton import RouteSkeleton

        sk = RouteSkeleton.model_validate({
            "days": [{"day_index": 0, "date": "2026-12-27", "city": "西安",
                      "focus_goals": [{"name": "秦陵"}], "sub_attraction_queries": [{"q": "兵马俑"}]}],
            "cities": [{"city": "西安"}],
            "tradeoffs": [{"item": "华山", "reason": "用户明确排除"}],
            "season_notes": [{"tip": "冬季注意保暖"}],
        })
        self.assertEqual(sk.tradeoffs, ["华山：用户明确排除"])
        self.assertEqual(sk.season_notes, ["冬季注意保暖"])
        self.assertEqual(sk.days[0].focus_goals, ["秦陵"])

        draft = PlanDraft.model_validate({
            "days": [{"day_index": 0}],
            "tradeoffs": [{"topic": "闭馆", "detail": "陕历博避开周一"}],
            "overall_suggestions": ["第一条建议", "第二条建议"],
        })
        self.assertEqual(draft.tradeoffs, ["闭馆：陕历博避开周一"])
        self.assertEqual(draft.overall_suggestions, "第一条建议\n第二条建议")

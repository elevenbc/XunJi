"""Offline P0 integration and counterexamples. No runtime settings or default stores."""

import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from fastapi import HTTPException
from loguru import logger
from pydantic import ValidationError

from app.api.routes import trip
from app.models.schemas import (
    CityStay, Hotel, Location, POIInfo, SourceReference, TripPlanResponse, TripRequest, TripSaveRequest,
)
from app.planner.candidates import CandidateRegistry, POICandidate, is_attraction_poi
from app.planner.intent import build_rule_brief, parse_planning_intent
from app.planner.pipeline import DomesticTripPlanner, _attach_evidence
from app.planner.response_parser import parse_trip_plan
from app.planner.route_optimizer import compute_plan_distance_km, optimize_plan_routes
from app.services.amap_service import AmapService
from app.services.domestic_trip_service import DomesticMapClient, check_day
from app.services.knowledge_ingestion import ExtractionError, extract_knowledge_from_notes
from app.services.llm_service import DirectOpenAILLM, LLMResponse
from app.services.task_manager import TripTaskManager
from app.storage.knowledge_repository import KnowledgeRepository
from app.storage.trip_repository import TripRepository
from test_domestic_planning import temporary_storage
from test_planner_pipeline import request, response
from test_route_optimizer_and_evals import day, names, plan


NOTES = "乌鲁木齐天山机场为起终点，全程自驾，想去禾木、喀纳斯、赛里木湖，其中喀纳斯和赛里木湖是重点，体验滑雪，不要购物"
SOURCE = {"kind": "amap", "url": "https://www.amap.com/detail/L", "title": "湖", "fetched_at": "2026-01-01"}
LAKE = Location(longitude=81.18, latitude=44.60)


class IntentTests(unittest.IsolatedAsyncioTestCase):
    def test_winter_loop(self):
        for city, scope in (("新疆", "province"), ("新疆维吾尔自治区", "province"), ("阿勒泰", "region"),
                            ("北疆", "region"), ("川西", "region")):
            req = TripRequest(city=city, start_date="2026-12-29", end_date="2027-01-06", travel_days=9,
                              transportation="公共交通", accommodation="民宿", free_text_input=NOTES)
            brief = build_rule_brief(req)
            self.assertEqual((brief.scope, brief.route_mode, brief.season), (scope, "regional_loop", "winter"))
            self.assertEqual(brief.origin_hub, "乌鲁木齐天山机场")
            self.assertEqual(brief.destination_hub, brief.origin_hub)
            self.assertEqual(brief.travel_mode, "自驾")
            self.assertEqual(brief.priority_spots, ["喀纳斯", "赛里木湖"])
            self.assertEqual(brief.activities, ["滑雪"])
            self.assertIn("购物", brief.exclusions)
            self.assertNotIn("其中喀纳斯", brief.requested_spots)
            self.assertTrue({"赛里木湖", "滑雪", "禾木", brief.origin_hub} <= set(brief.spot_queries))
            self.assertTrue(any("冬季" in query and "滑雪" in query for query in brief.guide_queries))

    def test_priority_wording_and_excluded_activities(self):
        req = request("新疆")
        req.free_text_input = "其中喀纳斯和赛里木湖作为重点，想徒步，不想滑雪、购物和露营"
        brief = build_rule_brief(req)
        self.assertEqual(brief.priority_spots, ["喀纳斯", "赛里木湖"])
        self.assertEqual(brief.activities, ["徒步"])
        self.assertCountEqual(brief.exclusions, ["滑雪", "购物", "露营"])
        self.assertFalse(set(brief.spot_queries).intersection(brief.exclusions))
        req.free_text_input = "起点是乌鲁木齐天山机场，终点是喀什机场，想逛商场"
        brief = build_rule_brief(req)
        self.assertEqual((brief.origin_hub, brief.destination_hub), ("乌鲁木齐天山机场", "喀什机场"))
        self.assertIn("购物", brief.activities)

    def test_defaults_bounds_and_overrides(self):
        self.assertEqual(CityStay(city="新疆", days=30).days, 30)
        with self.assertRaises(ValidationError):
            CityStay(city="北京", days=31)
        req = request("北京")
        self.assertEqual((req.scope, req.route_mode), ("auto", "auto"))
        self.assertEqual(build_rule_brief(req).route_mode, "urban")
        req.scope, req.route_mode = "province", "strict_stays"
        self.assertEqual(build_rule_brief(req).route_mode, "strict_stays")

    async def test_optional_extractor_errors_and_unmentioned_entities(self):
        req = request("北京")
        llm = SimpleNamespace(ainvoke=AsyncMock(side_effect=[TimeoutError(), LLMResponse("oops"),
            LLMResponse('{"requested_spots":["西湖","故宫"]}')]))
        await parse_planning_intent(req, llm)
        llm.ainvoke.assert_not_awaited()
        req.free_text_input = "希望安排故宫"
        for _ in range(2):
            self.assertEqual(await parse_planning_intent(req, llm), build_rule_brief(req))
        self.assertEqual((await parse_planning_intent(req, llm)).requested_spots, ["故宫"])


class CandidateTests(unittest.TestCase):
    def test_role_filters_and_exceptions(self):
        for name in ("喀纳斯购物广场", "阿勒泰禾木景区虎啸山庄C座", "景区停车场", "游客中心停车场", "风景区售票处",
                     "加油站", "公寓", "百货商场", "酒店", "民宿2号楼", "银行", "政府机关", "医院", "收费站"):
            self.assertFalse(is_attraction_poi(name), name)
        for name in ("喀纳斯景区", "月亮湾", "将军山国际滑雪度假区", "中俄老码头风情街", "古镇", "步行街", "公园", "博物馆"):
            self.assertTrue(is_attraction_poi(name), name)
        for code in ("060100", "100100", "150900", "160100", "170000"):
            self.assertFalse(is_attraction_poi("路边设施", typecode=code))
        self.assertFalse(is_attraction_poi("某单位", "公司企业"))
        self.assertTrue(is_attraction_poi("喀纳斯购物广场", allow_shopping=True))
        self.assertTrue(is_attraction_poi("老城步行街", "购物服务", "060000"))
        self.assertFalse(is_attraction_poi("商场停车场", allow_shopping=True))

    def test_role_ids_aliases_and_ambiguous_regions(self):
        registry = CandidateRegistry()
        for role, expected in (("attraction", "P001"), ("hotel", "H001"), ("meal", "M001")):
            candidate = registry.register(POICandidate("天山", "新疆", role=role, location=LAKE))
            self.assertEqual(candidate.candidate_id, expected)
        again = registry.register(POICandidate("天 山·国家地质公园", "新疆", aliases=["山峰"]))
        self.assertEqual(again.candidate_id, "P001")
        self.assertIs(again, registry.match("山峰", "新疆"))
        registry.register(POICandidate("天山", "其他地区", location=LAKE))
        self.assertIsNone(registry.match("天山", "第三地", cross_region=True))
        self.assertIsNone(registry.match("月亮湾", "新疆"))

    def test_administrative_names_disambiguate_same_name_and_reuse_map_identity(self):
        registry = CandidateRegistry()
        for city in ("嘉兴", "杭州"):
            registry.register(POICandidate("月亮湾", "浙江", cityname=city + "市", poi_id=city))
        self.assertIsNone(registry.match("月亮湾", "浙江"))
        item = registry.match("月亮湾", "杭州")
        self.assertEqual(item.poi_id, "杭州")
        self.assertIs(registry.register(POICandidate("月亮湾景区", "杭州", poi_id="杭州")), item)
        self.assertEqual(len(registry.by_id), 2)

    def test_cross_region_alias_not_coordinate(self):
        result = plan(day(1, 1, city="博尔塔拉"))
        result.route_mode = "regional_loop"
        lake, other = result.days[0].attractions
        lake.name, other.name = "赛里木湖", "未知景点"
        other.location = LAKE
        _attach_evidence(result, request("新疆"), {"新疆": {"赛里木湖风景区": {
            "location": LAKE.model_dump(), "sources": [SOURCE], "poi_id": "L",
        }}})
        self.assertEqual((lake.location, lake.poi_id, lake.sources[0].url), (LAKE, "L", SOURCE["url"]))
        self.assertFalse(other.sources)


class OptimizerTests(unittest.TestCase):
    def test_no_cross_day_swaps_for_each_barrier(self):
        for key, value in (("route_mode", "regional_loop"), ("scope", "province"), ("scope", "region"),
                           ("zone", "禾木"), ("overnight_zone", "布尔津"), ("transportation", "自驾"), ("far", True)):
            original = plan(day(0, 12, city="阿勒泰"), day(1, 11, city="阿勒泰"))
            if key == "far":
                for stop in original.days[1].attractions:
                    stop.location.longitude += 1
            else:
                setattr(original if key in ("route_mode", "scope") else original.days[1], key, value)
            with patch("app.planner.route_optimizer._cluster") as cluster:
                optimized, stats = optimize_plan_routes(original)
            cluster.assert_not_called()
            self.assertEqual(stats["cross_day_swaps"], 0)
            for old, new in zip(original.days, optimized.days):
                self.assertCountEqual(names(old), names(new))

    def test_two_hotels_reverse_path_and_never_increase_cost(self):
        for offsets in ((0, 1, 2), (2, 0, 1), tuple(range(10))):
            original = plan(day(3), day(*offsets))
            original.days[0].hotel = Hotel(name="起", location=day(12).attractions[0].location)
            original.days[1].hotel = Hotel(name="终", location=day(-1).attractions[0].location)
            optimized, stats = optimize_plan_routes(original)
            self.assertEqual(names(optimized.days[1]), names(day(*sorted(offsets, reverse=True))))
            self.assertLess(compute_plan_distance_km(optimized), compute_plan_distance_km(original))
            self.assertGreater(stats["saved_km"], 0)


class ParsingTests(unittest.TestCase):
    def test_truncation_missing_day_and_bad_sequence(self):
        req = request("新疆", "新疆")
        data = json.loads(response("新疆", "新疆"))
        for key, value in (("date", "2026-10-01"), ("day_index", 4)):
            changed = json.loads(response("新疆", "新疆"))
            changed["days"][1][key] = value
            with self.assertRaises(ValueError):
                parse_trip_plan(json.dumps(changed), req)
        data["days"].pop()
        for raw in (json.dumps(data), json.dumps(data, sort_keys=True)[:-1]):
            with self.assertRaises(ValueError):
                parse_trip_plan(raw, req)

    def test_forged_identifiers_and_sources_are_removed(self):
        data = json.loads(response("新疆"))
        first = data["days"][0]
        forged = dict(name="假", poi_id="P001", sources=[SOURCE])
        first["hotel"], first["meals"] = forged, [dict(forged, type="lunch")]
        first["attractions"][0].update(forged)
        result = parse_trip_plan(json.dumps(data), request("新疆")).days[0]
        for stop in (result.hotel, result.meals[0], result.attractions[0]):
            self.assertEqual((stop.poi_id, stop.sources), ("", []))


class PipelineTests(unittest.IsolatedAsyncioTestCase):
    async def test_cross_region_recall_and_repair(self):
        req = request("阿勒泰")
        req.free_text_input = NOTES
        good = json.loads(response("阿勒泰"))
        good["days"][0]["city"] = "博尔塔拉"
        good["days"][0]["attractions"][0]["name"] = "赛里木湖"
        bad = dict(good, days=[])
        llm = SimpleNamespace(ainvoke=AsyncMock(side_effect=[LLMResponse(json.dumps(bad)), LLMResponse(json.dumps(good))]))
        hit = POIInfo(id="L", name="赛里木湖风景区", type="景区", address="博州", location=LAKE)
        junk = hit.model_copy(update={"name": "景区停车场"})

        def search(term, city, **kwargs):
            return [junk, hit] if term == "赛里木湖" else []

        maps = SimpleNamespace(aget_weather=AsyncMock(return_value=[]), asearch_poi=AsyncMock(side_effect=search))
        repo = KnowledgeRepository(self.enterContext(temporary_storage()) / "test.db")
        planner = DomesticTripPlanner(llm, maps, repo)
        with patch("app.services.xhs_service.search_xhs_attractions", return_value='{"name":"超市"}') as guide:
            result = await planner.plan_trip(req)
        self.assertEqual(llm.ainvoke.await_count, 2)
        self.assertIn("json_repair", planner.last_metrics.fallbacks)
        for term in ("滑雪", "赛里木湖", "乌鲁木齐天山机场"):
            maps.asearch_poi.assert_any_await(term, "阿勒泰", citylimit=False, limit=4)
        self.assertTrue(any("赛里木湖" in c.args[1] for c in guide.call_args_list))
        prompt = llm.ainvoke.await_args_list[0].args[0][-1]["content"]
        self.assertNotIn("停车场", prompt)
        self.assertNotIn("超市", prompt)
        self.assertIn("交通方式：自驾", prompt)
        self.assertEqual(result.route_mode, "regional_loop")
        self.assertEqual(result.planning_brief["activities"], ["滑雪"])
        self.assertEqual(result.days[0].attractions[0].location, LAKE)

    async def test_zero_stop_edit_round_trip(self):
        repo = TripRepository(self.enterContext(temporary_storage()) / "edits.db")
        manager = TripTaskManager(repo)
        original = plan(day(transfer=True))
        original.scope, original.route_mode = "province", "regional_loop"
        manager.create_task("regional")
        manager.update_task("regional", status="completed", strict=True,
                            result=TripPlanResponse(success=True, plan_id="regional", data=original))
        draft = original.model_copy(deep=True)
        draft.days[0].start_time = "08:00"
        with patch.object(trip, "task_manager", manager), patch.object(trip, "DomesticMapClient"):
            saved = await trip.save_trip_plan("regional", TripSaveRequest(plan=draft))
        self.assertEqual(saved.revision, 2)
        self.assertEqual(repo.get_plan_task("regional")["result"]["data"]["days"][0]["attractions"], [])
        draft.days[0].is_transfer_day = False
        for kind in ("arrival", "departure", "rest", "transfer"):
            draft.days[0].day_type = kind
            trip._validate_draft(draft, original)
        for kind in ("mixed", "sightseeing"):
            draft.days[0].day_type = kind
            with self.assertRaises(HTTPException):
                trip._validate_draft(draft, original)


class MapTests(unittest.IsolatedAsyncioTestCase):
    async def test_poi_metadata_and_coordinate_route(self):
        maps = AmapService(api_key="")
        meta = dict(adcode="652700", typecode="110000", cityname="博州", adname="博乐市", pname="新疆")
        with patch.object(maps, "_get", side_effect=[
            {"pois": [dict(meta, location="81.18,44.6", name="赛里木湖")]},
            {"route": {"paths": [{"duration": "1800", "distance": "21000"}]}}, {},
        ]) as get, patch.object(maps, "ageocode") as geocode:
            hit, = await maps.asearch_poi("湖", "新疆")
            self.assertEqual(hit.model_dump(include=set(meta)), meta)
            end = Location(longitude=82, latitude=45)
            leg = await maps.aget_route_leg(LAKE, end)
            self.assertEqual((leg["duration"], leg["distance"]), (1800, 21000))
            get.assert_awaited_with("v3/direction/driving", origin="81.18,44.6", destination="82.0,45.0")
            self.assertIsNone(await maps.aget_route_leg(LAKE, end))
            geocode.assert_not_called()

    async def test_failure_preserves_existing_sources(self):
        original = day(0)
        stop = original.attractions[0]
        stop.poi_id = "L"
        stop.sources = [SourceReference(**SOURCE), SourceReference(**dict(SOURCE, kind="note"))]
        maps = SimpleNamespace(lookup=AsyncMock(side_effect=[None, TimeoutError(),
            dict(name=stop.name, id="new", location="116.3,39.9")]))
        for _ in range(2):
            checked = await check_day(original, "新疆", maps)
            self.assertEqual(checked.attractions[0].sources, stop.sources)
            self.assertEqual(checked.attractions[0].poi_id, "L")
        updated = (await check_day(original, "新疆", maps)).attractions[0]
        self.assertEqual(updated.poi_id, "new")
        self.assertEqual([s.kind for s in updated.sources], ["note", "amap"])

    async def test_unrestricted_retry_once_and_cached(self):
        stop = day(1).attractions[0]
        stop.name = "赛里木湖"
        hit = dict(name="赛里木湖风景区", cityname="博州", location="81.18,44.6")
        async with DomesticMapClient(api_key="") as maps:
            with patch.object(maps, "_get", side_effect=[{}, {"pois": [hit]}]) as get:
                for _ in range(2):
                    self.assertEqual(await maps.lookup(stop, "阿勒泰"), hit)
                self.assertEqual(get.await_count, 2)
                self.assertEqual(get.await_args.args[1]["city_limit"], "false")


class ExtractionTests(unittest.TestCase):
    notes = [{"note_id": "a", "text": "月亮湾" + "PRIVATE" * 500, "fetched_at": "2026-10-01"}]

    def test_empty_or_truncated_retry_redacted_metadata_and_filter(self):
        logs = []
        self.addCleanup(logger.remove, logger.add(logs.append, format="{message}"))
        for first in ("", "无结果", '{"pois":['):
            llm = SimpleNamespace(invoke_with_meta=Mock(side_effect=[
                LLMResponse(first, completion_tokens=8192, finish_reason="length", reasoning_tokens=8100),
                LLMResponse('{"pois":[{"name":"月亮湾"},{"name":"景区停车场"}]}', finish_reason="stop"),
            ]))
            geo = Mock(return_value=None)
            pois, _ = extract_knowledge_from_notes("新疆", self.notes, llm=llm, geocoder=geo)
            self.assertEqual([p["name"] for p in pois], ["月亮湾"])
            geo.assert_called_once_with("月亮湾", "新疆")
            one, two = llm.invoke_with_meta.call_args_list
            self.assertEqual(one.kwargs["max_tokens"], 8192)
            self.assertEqual(two.kwargs["response_format"], {"type": "json_object"})
            self.assertLess(len(two.args[0][1]["content"]), len(one.args[0][1]["content"]))
            self.assertNotIn("paired_routes", two.args[0][0]["content"])
        self.assertNotIn("PRIVATE", "".join(logs))
        for token in ("stage=xhs_extract", "city=新疆", "notes_fetched=1", "finish_reason=length",
                      "completion_tokens=8192", "reasoning_tokens=8100", "content_chars=0", "parse_status=ok"):
            self.assertIn(token, "".join(logs))

    def test_retry_limit_and_legacy_signature(self):
        calls = []

        def invoke(messages, temperature, max_tokens):
            calls.append(messages)
            return ""

        with self.assertRaises(ExtractionError):
            extract_knowledge_from_notes("新疆", self.notes, llm=SimpleNamespace(invoke=invoke), lightweight=True)
        self.assertEqual(len(calls), 2)
        self.assertNotIn("paired_routes", calls[0][0]["content"])
        llm = SimpleNamespace(invoke_with_meta=Mock(return_value=LLMResponse("", finish_reason="content_filter")))
        with self.assertRaises(ExtractionError):
            extract_knowledge_from_notes("新疆", self.notes, llm=llm)
        llm.invoke_with_meta.assert_called_once()

    def test_legacy_truncated_json_without_usage(self):
        llm = SimpleNamespace(invoke=Mock(side_effect=['{"pois":[', '{"pois":[{"name":"月亮湾"}]}']))
        pois, _ = extract_knowledge_from_notes("新疆", self.notes, llm=llm, geocoder=Mock(return_value=None))
        self.assertEqual([p["name"] for p in pois], ["月亮湾"])
        self.assertEqual(llm.invoke.call_count, 2)

    def test_openai_sync_usage_variants(self):
        model = DirectOpenAILLM.__new__(DirectOpenAILLM)
        model.model, model._client = "offline", Mock()
        choice = SimpleNamespace(finish_reason="length", message=SimpleNamespace(content=None))
        for fields in ({"reasoning_tokens": 7}, {"completion_tokens_details": SimpleNamespace(reasoning_tokens=7)}):
            usage = SimpleNamespace(prompt_tokens=2, completion_tokens=9, **fields)
            model._client.chat.completions.create.return_value = SimpleNamespace(choices=[choice], usage=usage)
            result = model.invoke_with_meta([])
            self.assertEqual((result.finish_reason, result.reasoning_tokens, result.total_tokens), ("length", 7, 11))
            self.assertEqual(model.invoke([]), "")

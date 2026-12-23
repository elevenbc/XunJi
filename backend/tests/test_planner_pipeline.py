"""Phase 1.2 离线回归测试。HTTP 传输、采集器和用户记忆全部使用本地替身。"""

import ast
import asyncio
import json
import os
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx
from fastapi import FastAPI
from loguru import logger

from app.agents import trip_planner_agent as facade
from app.api.routes import map as map_routes, trip
from app.models.schemas import Location, POIInfo, TripPlan, TripRequest, WeatherInfo
from app.planner.pipeline import DomesticTripPlanner
from app.planner.prompts import extract_focus_terms
from app.planner.response_parser import (
    fix_unescaped_quotes, parse_trip_plan, repair_truncated_json, sanitize_json_str,
)
from app.services.amap_service import AmapService
from app.services.llm_service import AnthropicLLM, DirectOpenAILLM, LLMResponse, anthropic_http
from app.services.xhs_service import XHSCookieExpiredError
from test_domestic_planning import temporary_storage


def request(*cities):
    return TripRequest(
        cities=[{"city": city, "days": 1} for city in cities],
        start_date="2026-10-01", end_date=f"2026-10-{len(cities):02}", travel_days=len(cities),
        transportation="步行", accommodation="经济型酒店", preferences=["文化"],
    )


def response(*cities):
    days = [{
        "date": f"2026-10-{i + 1:02}", "day_index": i, "description": "游览",
        "transportation": "步行", "accommodation": "酒店",
        "attractions": [{
            "name": "公园", "address": "东路", "location": {"longitude": 116.4, "latitude": 39.9},
            "visit_duration": 90, "description": "散步", "name_zh": "模型编造",
            "ticket_price_source": "manual", "sources": [{"url": "https://forged.invalid"}],
        }],
    } for i, _ in enumerate(cities)]
    return json.dumps({
        "city": cities[0], "start_date": days[0]["date"], "end_date": days[-1]["date"],
        "days": days, "overall_suggestions": "提前预约",
    }, ensure_ascii=False)


class DependencyTests(unittest.TestCase):
    def test_no_agent_framework_imports(self):
        forbidden = {"hello_agents", "fastmcp"}
        files = list((Path(__file__).resolve().parents[1] / "app").rglob("*.py"))
        self.assertTrue(files)
        for file in files:
            for node in ast.walk(ast.parse(file.read_text(encoding="utf-8-sig"))):
                if isinstance(node, ast.ImportFrom):
                    self.assertNotIn((node.module or "").split(".")[0], forbidden, str(file))
                elif isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertNotIn(alias.name.split(".")[0], forbidden, str(file))

    def test_compatibility_facade_and_reset(self):
        self.assertIs(facade.MultiAgentTripPlanner, DomesticTripPlanner)
        with patch("app.planner.pipeline.get_llm"), patch("app.planner.pipeline.get_amap_service"):
            facade.reset_trip_planner_agent()
            self.addCleanup(facade.reset_trip_planner_agent)
            first = facade.get_trip_planner_agent()
            self.assertIs(first, facade.get_trip_planner_agent())
            facade.reset_trip_planner_agent()
            self.assertIsNot(first, facade.get_trip_planner_agent())


class AmapTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.maps = AmapService(api_key="SECRET-DO-NOT-LOG")
        self.send = self.enterContext(patch.object(httpx.AsyncHTTPTransport, "handle_async_request"))

    async def test_poi_and_weather(self):
        self.send.side_effect = [
            httpx.Response(200, json={"status": "1", "pois": [
                {"name": "缺少坐标", "location": []},
                {"id": "P", "name": "饭店", "location": "116.4,39.9", "address": "东街",
                 "type": "酒店", "business": {"tel": "1234"}},
            ]}),
            httpx.Response(200, json={"status": "1", "forecasts": [{"casts": [
                {"date": "2026-10-01", "daytemp": "22", "nighttemp": "9", "dayweather": "晴",
                 "nightweather": "阴", "daywind": "西", "daypower": "3"},
            ]}]}),
        ]
        pois = await self.maps.asearch_poi("饭店", "北京", False, 3)
        self.assertEqual(pois, [POIInfo(id="P", name="饭店", type="酒店", address="东街", tel="1234",
                                       location=Location(longitude=116.4, latitude=39.9))])
        url = self.send.await_args.args[0].url
        self.assertEqual((url.scheme, url.host, url.path), ("https", "restapi.amap.com", "/v5/place/text"))
        self.assertEqual([url.params[k] for k in ("keywords", "region", "city_limit", "page_size")],
                         ["饭店", "北京", "false", "3"])
        weather = await self.maps.aget_weather("中国-北京")
        self.assertEqual(weather, [WeatherInfo(city="北京", date="2026-10-01", day_temp=22, night_temp=9,
                                              day_weather="晴", night_weather="阴", wind_direction="西", wind_power="3")])
        url = self.send.await_args.args[0].url
        self.assertEqual((url.path, url.params["city"], url.params["extensions"]),
                         ("/v3/weather/weatherInfo", "北京", "all"))

    async def test_geocode_and_directions(self):
        def handle(req):
            if req.url.path == "/v3/geocode/geo":
                loc = "116.1,39.2" if req.url.params["address"] == "起点" else "116.2,39.3"
                return httpx.Response(200, json={"status": "1", "geocodes": [{"location": loc}]})
            key = "transits" if "transit" in req.url.path else "paths"
            return httpx.Response(200, json={"status": "1", "route": {key: [{"distance": "123.5", "duration": "95"}]}})

        self.send.side_effect = handle
        self.assertEqual(await self.maps.ageocode("起点", "北京"), Location(longitude=116.1, latitude=39.2))
        self.assertEqual(self.send.await_args.args[0].url.params["city"], "北京")
        for mode in ("walking", "driving", "transit"):
            result = await self.maps.aplan_route("起点", "终点", "北京", "天津", mode)
            self.assertEqual((result["distance"], result["duration"], result["route_type"]), (123.5, 95, mode))
            self.assertTrue(result["description"])
            url = self.send.await_args.args[0].url
            self.assertEqual(url.path, "/v3/direction/" + ("transit/integrated" if mode == "transit" else mode))
            self.assertEqual((url.params["origin"], url.params["destination"]), ("116.1,39.2", "116.2,39.3"))
            if mode == "transit":
                self.assertEqual((url.params["city"], url.params["cityd"]), ("北京", "天津"))

    async def test_errors_do_not_leak_key(self):
        logs = []
        sink = logger.add(logs.append, format="{message}")
        self.addCleanup(logger.remove, sink)
        self.send.side_effect = [
            httpx.Response(403, text=self.maps.api_key),
            httpx.ConnectError(f"failed key={self.maps.api_key}"),
            httpx.Response(200, json={"status": "0", "info": self.maps.api_key}),
            httpx.Response(200, json={"status": "1", "geocodes": [{"location": "NaN,0"}]}),
            httpx.Response(200, text="not json"),
        ]
        with self.assertLogs("httpx", "INFO") as http_logs:
            self.assertEqual(await self.maps.asearch_poi("酒店", "北京"), [])
            self.assertEqual(await self.maps.aget_weather("北京"), [])
            self.assertIsNone(await self.maps.ageocode("故宫"))
            self.assertEqual(await self.maps.aplan_route("A", "B"), {})
        self.assertTrue(logs)
        self.assertNotIn(self.maps.api_key, "".join(logs + http_logs.output))

    async def test_missing_or_invalid_route_is_not_a_zero_length_trip(self):
        with patch.object(self.maps, "ageocode", return_value=Location(longitude=116, latitude=39)):
            for paths in ([], [{"distance": "bad", "duration": "12"}], [{"distance": "1", "duration": "-1"}]):
                self.send.return_value = httpx.Response(200, json={"status": "1", "route": {"paths": paths}})
                self.assertEqual(await self.maps.aplan_route("A", "B"), {})

    async def test_sync_api_in_running_loop_and_missing_key(self):
        self.send.return_value = httpx.Response(200, json={"status": "1", "geocodes": [{"location": "116,39"}]})
        self.assertEqual(self.maps.geocode("故宫"), Location(longitude=116, latitude=39))
        empty = AmapService(api_key="")
        self.assertEqual(empty.get_weather("北京"), [])
        self.assertEqual(empty.search_poi("酒店", "北京"), [])
        self.assertEqual(empty.plan_route("A", "B"), {})
        self.assertEqual(empty.get_poi_detail("id"), {})
        self.send.assert_awaited_once()

    def test_collector_geocodes_chinese_name_with_amap(self):
        from app.services.xhs_service import geocode_amap
        with patch("app.services.map_dispatcher.get_amap_service", return_value=self.maps):
            self.send.return_value = httpx.Response(200, json={"status": "1", "geocodes": [
                {"location": "116.4,39.9"},
            ]})
            self.assertEqual(geocode_amap("Palace", "北京", name_zh="故宫"), {"longitude": 116.4, "latitude": 39.9})
            self.assertEqual(self.send.await_args.args[0].url.params["address"], "故宫")


class ParserTests(unittest.TestCase):
    def test_comments_math_and_quoted_content(self):
        raw = '''```json
        {“total”：30+54=84, "other": (30 + 54) * 2 / 4, // price
         ‘cost’:30+54 /* price */, "net": 90-6, /* note */ "text":"http://test/30+54, }\\n今天\x01",}
        ```'''
        data = json.loads(sanitize_json_str(raw))
        self.assertEqual(data, {"total": 84, "other": 42, "cost": 84, "net": 84, "text": "http://test/30+54, }\n今天"})

    def test_unsafe_expressions_never_execute(self):
        with patch("os.system") as system:
            for expr in ('__import__("os").system("bad")', '2**99999999', '1/0', '1+foo()'):
                with self.assertRaises(json.JSONDecodeError):
                    json.loads(sanitize_json_str('{"total":' + expr + '}'))
            system.assert_not_called()

    def test_quote_repair(self):
        raw = '{"description":"参观"故宫"后散步","tag":"ok"}'
        self.assertEqual(json.loads(fix_unescaped_quotes(raw))["description"], '参观"故宫"后散步')
        text = response("北京").replace("提前预约", '请先"预约"再出行')
        self.assertEqual(parse_trip_plan(text, request("北京")).overall_suggestions, '请先"预约"再出行')

    def test_truncated_string_and_nested_arrays(self):
        self.assertEqual(json.loads(repair_truncated_json('{"a":[{"b":"a}b')), {"a": [{"b": "a}b"}]})
        self.assertEqual(json.loads(repair_truncated_json('{"a":1,"bad":')), {"a": 1})
        plan = parse_trip_plan(response("北京")[:-2], request("北京"))
        self.assertEqual(plan.overall_suggestions, "提前预约")

    def test_parse_fenced_plan_and_check_schema(self):
        raw = "计划如下 {参考}\n```json\n" + response("北京")[:-1] + ', "budget":{"total":30+54,},}\n```\n结束'
        plan = parse_trip_plan(raw, request("北京"))
        self.assertIsInstance(plan, TripPlan)
        self.assertEqual(plan.budget.total, 84)
        with self.assertRaisesRegex(ValueError, "visit_duration"):
            parse_trip_plan(response("北京").replace("90", '"bad"'), request("北京"))
        for invalid in ("not json", '{"days": [oops]}', '{}'):
            with self.assertRaisesRegex(ValueError, "JSON"):
                parse_trip_plan(invalid, request("北京"))


class PlannerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = self.enterContext(temporary_storage())
        self.enterContext(patch.dict(os.environ, {
            "ENABLE_USER_MEMORY": "false", "TRIP_PLANNER_TIMEOUT": "180", "APP_DB_PATH": str(root / "app.db"),
        }))
        self.xhs = self.enterContext(patch("app.services.xhs_service.search_xhs_attractions", return_value="公园"))
        self.maps = SimpleNamespace(aget_weather=AsyncMock(return_value=[]), asearch_poi=AsyncMock(return_value=[]))
        self.llm = SimpleNamespace(provider="openai-compatible", ainvoke=AsyncMock(
            return_value=LLMResponse(response("北京"), 7, 5, 12, 42, "mock")
        ))
        self.planner = DomesticTripPlanner(self.llm, self.maps)

    async def test_focus_terms_prompt_and_verified_candidates(self):
        notes = "喀纳斯是重点，想深度玩两天"
        self.assertEqual(extract_focus_terms(notes), ["喀纳斯"])
        self.assertEqual(extract_focus_terms("想去禾木、禾木和兵马俑，博物馆、早茶、迪士尼"),
                         ["禾木", "兵马俑", "博物馆", "早茶"])
        self.assertEqual(extract_focus_terms("不要去迪士尼，想吃早茶"), ["早茶"])
        self.assertEqual(extract_focus_terms("早茶，想去颐和园，故宫是重点"), ["故宫", "早茶", "颐和园"])
        req = request("阿勒泰")
        req.free_text_input = f"  {notes}  "
        hit = POIInfo(id="lake", name="喀纳斯湖", address="喀纳斯", type="风景名胜",
                      location=Location(longitude=87.04, latitude=48.8))
        outside = hit.model_copy(update={"name": "境外景点", "location": Location(longitude=1, latitude=1)})
        self.maps.asearch_poi.side_effect = lambda term, city, limit: [hit, outside] if term == "喀纳斯" else []
        self.llm.ainvoke.return_value = LLMResponse(response("阿勒泰").replace("公园", hit.name))
        plan = await self.planner.plan_trip(req)
        self.maps.asearch_poi.assert_any_await("喀纳斯", "阿勒泰", limit=4)
        self.assertEqual(self.xhs.call_args.args[1], "文化")
        prompt = self.llm.ainvoke.await_args.args[0][1]["content"]
        self.assertTrue(prompt.startswith("【用户核心备注与最高优先级要求（必须重点突出落实）】"))
        for expected in (notes, "识别出的重点关键词：喀纳斯", "overall_suggestions 的第一条", "喀纳斯湖", "87.04"):
            self.assertIn(expected, prompt)
        self.assertNotIn("境外景点", prompt)
        self.assertEqual(plan.focus_notes, notes)
        stop = plan.days[0].attractions[0]
        self.assertEqual(stop.location, hit.location)
        self.assertEqual(stop.sources[0].url, "https://www.amap.com/detail/lake")

    async def test_collectors_overlap_across_cities_and_evidence_is_city_scoped(self):
        # 所有采集器都开始后才允许返回，不依赖机器速度或执行顺序。
        loop = asyncio.get_running_loop()
        entered = set()
        ready = asyncio.Event()
        release = threading.Event()
        cities = ("北京", "天津")

        def mark(city, kind):
            entered.add((city, kind))
            if len(entered) == 6:
                release.set()
                ready.set()

        def collect(city, keywords, language, evidence):
            loop.call_soon_threadsafe(mark, city, "xhs")
            if not release.wait(5):
                return ""
            if city == "北京":
                evidence["公园"] = {"name_zh": "北京公园", "sources": [{
                    "kind": "xhs", "url": "https://example.org/real", "title": "游记", "fetched_at": "2026-01-01",
                }]}
            return f"{city}游记"

        async def weather(city):
            mark(city, "weather")
            await ready.wait()
            return [WeatherInfo(city=city, date="2026-10-01", day_weather="多云", day_temp=23)]

        async def hotels(keywords, city, **kwargs):
            mark(city, "hotels")
            await ready.wait()
            return [POIInfo(id="1", name=f"{city}客栈", type="酒店", address="长街",
                            location=Location(longitude=116.4, latitude=39.9))]

        self.xhs.side_effect = collect
        self.maps.aget_weather.side_effect = weather
        self.maps.asearch_poi.side_effect = hotels
        self.llm.ainvoke.return_value = LLMResponse(response(*cities), 7, 5, 12, 42)
        progress = AsyncMock()
        try:
            plan = await asyncio.wait_for(self.planner.plan_trip(request(*cities), progress), 4)
        finally:
            release.set()
        self.assertEqual(len(entered), 6)
        self.assertEqual(plan.cities, list(cities))
        self.assertEqual([d.city for d in plan.days], list(cities))
        first, second = [d.attractions[0] for d in plan.days]
        self.assertEqual([s.url for s in first.sources], ["https://example.org/real"])
        self.assertEqual(first.name_zh, "北京公园")
        self.assertEqual((second.name_zh, second.sources), ("", []))
        self.assertEqual((first.ticket_price_source, second.ticket_price_source), ("estimated", "estimated"))
        call = self.llm.ainvoke.await_args
        self.assertEqual(call.kwargs["response_format"], {"type": "json_object"})
        self.assertEqual(call.kwargs["timeout"], 180)
        for expected in ("北京游记", "天津游记", "多云", "23℃", "北京客栈", "天津客栈"):
            self.assertIn(expected, call.args[0][1]["content"])
        self.assertEqual(progress.await_args.args[0], "planning")
        metrics = self.planner.last_metrics
        self.assertEqual((metrics.prompt_tokens, metrics.completion_tokens, metrics.total_tokens), (7, 5, 12))
        self.assertEqual(metrics.llm_latency_ms, 42)
        self.assertEqual(metrics.fallbacks, [])
        self.assertGreaterEqual(metrics.total_ms, 0)
        self.assertTrue({"collect", "llm", "parse"} <= metrics.stage_ms.keys())

    async def test_missing_and_failed_lookups_and_timeout_retry(self):
        self.maps.aget_weather.side_effect = httpx.ReadTimeout("weather timeout")
        self.llm.ainvoke.side_effect = [TimeoutError(), self.llm.ainvoke.return_value]
        with patch.dict(os.environ, {"TRIP_PLANNER_TIMEOUT": "90"}):
            plan = await self.planner.plan_trip(request("北京"))
        self.assertEqual((plan.cities, plan.days[0].city), (["北京"], "北京"))
        self.assertEqual(self.llm.ainvoke.await_count, 2)
        for call in self.llm.ainvoke.await_args_list:
            self.assertEqual(call.kwargs["timeout"], 90)
            self.assertIn("暂无天气预报", call.args[0][1]["content"])
            self.assertIn("暂无酒店查询结果", call.args[0][1]["content"])
        self.assertCountEqual(self.planner.last_metrics.fallbacks, ["weather:北京", "hotels:北京", "timeout_retry"])
        self.assertEqual(self.planner.last_metrics.total_tokens, 12)

    async def test_second_timeout_propagates(self):
        self.llm.ainvoke.side_effect = httpx.ReadTimeout("timeout")
        with self.assertRaises(httpx.ReadTimeout):
            await self.planner.plan_trip(request("北京"))
        self.assertEqual(self.llm.ainvoke.await_count, 2)

    async def test_deadline_cancels_slow_attempt_and_other_errors_do_not_retry(self):
        cancelled = asyncio.Event()

        async def slow_first(*args, **kwargs):
            if not cancelled.is_set():
                try:
                    await asyncio.Event().wait()
                finally:
                    cancelled.set()
            return LLMResponse(response("北京"))

        self.llm.ainvoke.side_effect = slow_first
        with patch.dict(os.environ, {"TRIP_PLANNER_TIMEOUT": "0.1"}), self.assertRaises(TimeoutError):
            await asyncio.wait_for(self.planner.plan_trip(request("北京")), 3)
        self.assertTrue(cancelled.is_set())
        self.llm.ainvoke.assert_awaited_once()
        self.llm.ainvoke.reset_mock()
        self.llm.ainvoke.side_effect = ValueError("invalid request")
        with self.assertRaisesRegex(ValueError, "invalid request"):
            await self.planner.plan_trip(request("北京"))
        self.llm.ainvoke.assert_awaited_once()

    async def test_hotel_and_xhs_failures_discard_even_well_formed_model_sources(self):
        self.maps.asearch_poi.side_effect = httpx.ConnectError("offline")
        self.xhs.side_effect = OSError("offline")
        raw = json.loads(response("北京"))
        raw["days"][0]["attractions"][0]["sources"] = [
            {"kind": "xhs", "title": "假游记", "url": "https://example.org/fake", "fetched_at": "2026-01-01"}
        ]
        self.llm.ainvoke.return_value = LLMResponse(json.dumps(raw))
        plan = await self.planner.plan_trip(request("北京"))
        self.assertEqual(plan.days[0].attractions[0].sources, [])
        self.assertIn("hotels:北京", self.planner.last_metrics.fallbacks)
        self.assertIn("attractions:北京", self.planner.last_metrics.fallbacks)
        self.assertIn("暂无酒店查询结果", self.llm.ainvoke.await_args.args[0][1]["content"])

    async def test_cookie_failure_is_not_wrapped_or_sent_to_llm(self):
        stopped = set()

        async def pending(city):
            try:
                await asyncio.Event().wait()
            finally:
                stopped.add(city)

        self.maps.aget_weather.side_effect = pending
        self.xhs.side_effect = XHSCookieExpiredError("expired")
        with self.assertRaisesRegex(XHSCookieExpiredError, "expired"):
            await asyncio.wait_for(self.planner.plan_trip(request("北京", "天津")), 3)
        self.assertEqual(stopped, {"北京", "天津"})
        self.llm.ainvoke.assert_not_called()

    async def test_auth_message_reaches_failed_task_and_fallback_reaches_saved_plan(self):
        self.xhs.side_effect = XHSCookieExpiredError("小红书登录已过期 (code=-100)，请更新 Cookie。")
        with patch.object(trip, "task_manager") as manager, patch.object(
                trip, "get_trip_planner_agent", return_value=self.planner):
            await trip._run_trip_planning("offline", request("北京"))
        task = manager.update_task.call_args.kwargs
        self.assertEqual(task["status"], "failed")
        self.assertIn("【认证失败】", task["error"])
        self.assertIn("code=-100", task["error"])

        def fallback(city, keywords, language, evidence):
            evidence.notice = "北京：已使用本地知识库。"
            return "公园"

        self.xhs.side_effect = fallback
        plan = await self.planner.plan_trip(request("北京"))
        self.assertEqual(plan.collection_notices, ["北京：已使用本地知识库。"])
        self.assertIn("xhs:北京", self.planner.last_metrics.fallbacks)

    async def test_sync_fake_and_optional_memory(self):
        req = request("北京")
        req.user_id = " traveler "
        req.language = "en-US"
        llm = SimpleNamespace(invoke=Mock(return_value=response("北京")))
        planner = DomesticTripPlanner(llm, self.maps)
        callback = Mock()
        memory = AsyncMock(return_value="避开拥挤时段")
        with patch.dict(os.environ, {"ENABLE_USER_MEMORY": "true"}), \
             patch("app.memory.MemoryManager.get_instance", return_value=SimpleNamespace(build_prompt_snippet=memory)):
            plan = await planner.plan_trip(req, progress_callback=callback)
        self.assertEqual(plan.days[0].city, "北京")
        memory.assert_awaited_once_with("traveler")
        self.assertIn("避开拥挤时段", llm.invoke.call_args.args[0][1]["content"])
        self.assertIn("English", llm.invoke.call_args.args[0][1]["content"])
        self.assertEqual(self.xhs.call_args.args[2], "en")
        callback.assert_called()

    async def test_async_repair_counts_both_responses(self):
        self.llm.provider = "anthropic"
        self.llm.ainvoke.side_effect = [LLMResponse("broken", 3, 2, 5, 17), self.llm.ainvoke.return_value]
        plan = await self.planner.plan_trip(request("北京"))
        self.assertEqual(plan.city, "北京")
        first, repair = self.llm.ainvoke.await_args_list
        self.assertNotIn("response_format", first.kwargs)
        self.assertEqual(repair.args[0][-1]["content"], "broken")
        metrics = self.planner.last_metrics
        self.assertEqual((metrics.prompt_tokens, metrics.completion_tokens, metrics.total_tokens), (10, 7, 17))
        self.assertEqual(metrics.llm_latency_ms, 59)
        self.assertIn("json_repair", metrics.fallbacks)


class LLMTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.send = self.enterContext(patch.object(httpx.AsyncHTTPTransport, "handle_async_request"))
        self.messages = [{"role": "system", "content": "system"}, {"role": "user", "content": "hello"}]

    def adapter(self, cls):
        llm = cls("test-model", "dummy", "https://mock.invalid/v1", 42)
        self.addAsyncCleanup(llm._async_client.close)
        self.addCleanup(llm._client.close)
        return llm

    async def test_openai_format_retry_and_usage(self):
        llm = self.adapter(DirectOpenAILLM)
        self.send.side_effect = [
            httpx.Response(400, json={"error": {"message": "unsupported response_format"}}),
            httpx.Response(200, json={"choices": [{"message": {"content": "ok", "role": "assistant"}}],
                                      "model": "actual", "usage": {"prompt_tokens": 4, "completion_tokens": 2, "total_tokens": 6}}),
        ]
        reply = await llm.ainvoke(self.messages, response_format={"type": "json_object"}, max_tokens=128, timeout=9)
        self.assertEqual((reply.content, reply.model, reply.prompt_tokens, reply.completion_tokens, reply.total_tokens),
                         ("ok", "actual", 4, 2, 6))
        self.assertGreaterEqual(reply.latency_ms, 0)
        first, second = [call.args[0] for call in self.send.await_args_list]
        params = json.loads(first.content)
        self.assertEqual(params.pop("response_format"), {"type": "json_object"})
        self.assertEqual(json.loads(second.content), params)
        self.assertEqual(second.extensions["timeout"]["read"], 9)

    async def test_missing_usage_text_and_sync_interfaces(self):
        llm = self.adapter(DirectOpenAILLM)
        payload = {"choices": [{"message": {"content": "ok", "role": "assistant"}}]}
        self.send.side_effect = [httpx.Response(200, json=payload), httpx.Response(200, json=payload)]
        reply = await llm.ainvoke(self.messages)
        self.assertEqual((reply.prompt_tokens, reply.completion_tokens, reply.total_tokens), (0, 0, 0))
        self.assertEqual(await llm.ainvoke_text(self.messages), "ok")
        with patch.object(httpx.HTTPTransport, "handle_request", return_value=httpx.Response(200, json=payload)):
            self.assertEqual(llm.invoke(self.messages), "ok")

    async def test_anthropic_system_usage_and_sync_compatibility(self):
        llm = self.adapter(AnthropicLLM)
        payload = {"id": "msg_1", "type": "message", "role": "assistant", "model": "claude",
                   "content": [{"type": "text", "text": "hello"}, {"type": "text", "text": "!"}],
                   "usage": {"input_tokens": 12, "output_tokens": 3}}
        with patch.object(anthropic_http.AsyncHTTPTransport, "handle_async_request",
                          return_value=anthropic_http.Response(200, json=payload)) as send:
            reply = await llm.ainvoke(self.messages, temperature=0.1, max_tokens=512, response_format={"type": "json_object"})
        self.assertEqual((reply.content, reply.model, reply.prompt_tokens, reply.completion_tokens, reply.total_tokens),
                         ("hello!", "claude", 12, 3, 15))
        self.assertGreaterEqual(reply.latency_ms, 0)
        data = json.loads(send.await_args.args[0].content)
        self.assertEqual(data["system"], "system")
        self.assertEqual(data["messages"], self.messages[1:])
        self.assertNotIn("response_format", data)
        self.assertEqual(data["max_tokens"], 512)
        with patch.object(anthropic_http.HTTPTransport, "handle_request", return_value=anthropic_http.Response(200, json=payload)):
            self.assertEqual(llm.invoke(self.messages), "hello!")


class RouteTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        app = FastAPI()
        app.include_router(trip.router, prefix="/api")
        app.include_router(map_routes.router, prefix="/api")
        self.client = await self.enterAsyncContext(
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        )

    async def test_health(self):
        self.assertEqual((await self.client.get("/api/trip/health")).json(), {
            "status": "healthy", "service": "trip-planner", "engine": "domestic-planner-pipeline", "provider": "amap",
        })
        for key in ("", "configured"):
            with patch.object(map_routes, "get_amap_service", return_value=AmapService(key)):
                self.assertEqual((await self.client.get("/api/map/health")).json(), {
                    "status": "healthy", "service": "map-service", "provider": "amap-rest", "configured": bool(key),
                })

    async def test_async_map_contracts(self):
        maps = SimpleNamespace(
            asearch_poi=AsyncMock(return_value=[]),
            aget_weather=AsyncMock(return_value=[WeatherInfo(date="2026-10-01", city="北京")]),
            aplan_route=AsyncMock(return_value={"distance": 500.0, "duration": 310, "description": "步行"}),
        )
        with patch.object(map_routes, "get_amap_service", return_value=maps):
            poi = await self.client.get("/api/map/poi", params={"city": "北京", "keywords": "景点"})
            weather = await self.client.get("/api/map/weather", params={"city": "北京"})
            route = await self.client.post("/api/map/route", json={"origin_address": "A", "destination_address": "B"})
        self.assertEqual(poi.json(), {"success": False, "message": "未获取到 POI 数据", "data": []})
        self.assertEqual(weather.json()["data"][0]["city"], "北京")
        self.assertEqual(route.json()["data"], {"route_type": "walking", "description": "步行", "distance": 500, "duration": 310})
        maps.asearch_poi.assert_awaited_once_with("景点", "北京", True)
        maps.aget_weather.assert_awaited_once_with("北京")
        maps.aplan_route.assert_awaited_once()

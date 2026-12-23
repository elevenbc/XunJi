"""Offline coverage of city retrieval, planner evidence and trip graph serialization."""

import math
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import networkx as nx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import config
from app.api.routes import knowledge
from app.knowledge_graph.city_graph import CityKnowledgeGraph
from app.knowledge_graph.retriever import GraphRAGContext, retrieve_city_subgraph
from app.models.schemas import TripPlan, TripPlanResponse, TripRequest, WeatherInfo
from app.planner.pipeline import DomesticTripPlanner
from app.services.knowledge_graph_service import build_knowledge_graph
from app.services.llm_service import LLMResponse
from app.storage.knowledge_repository import KnowledgeRepository
from test_domestic_planning import attraction, day, temporary_storage


SOURCE = {"kind": "xhs", "url": "https://example.invalid/guide", "title": "北京游记",
          "fetched_at": "2026-01-02"}
LOCATION = {"longitude": 116.4, "latitude": 39.9}


class IsolatedGraphCase(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(temporary_storage())
        self.enterContext(patch.dict(os.environ, APP_DB_PATH=str(self.root / "knowledge.db")))
        self.enterContext(patch.object(config, "_RUNTIME_SETTINGS_FILE", self.root / "runtime_settings.json"))
        self.repo = KnowledgeRepository()

    def poi(self, name, **kwargs):
        return self.repo.upsert_poi({"city": "北京", "name": name, **kwargs})["poi_key"]

    def paired(self):
        self.repo.upsert_note({"note_id": "n1", "city": "北京", "raw_text": "游记正文", **SOURCE})
        a = self.poi("故宫", location=LOCATION, zone="东城", category="博物馆", tags=["历史"],
                     sources=[SOURCE], reservation_required=True, reservation_tips="提前七天预约")
        b = self.poi("景山", longitude=116.4, latitude=39.91, zone="东城", pitfalls="错开高峰")
        self.repo.upsert_edge("北京", a, b, "PAIRED_WITH", weight_delta=3, evidence_note_id="n1")
        return a, b


class CityGraphTests(IsolatedGraphCase):
    def test_typed_graph_stats_and_export(self):
        a, b = self.paired()
        self.poi("故宫")
        c = self.poi("颐和园", sources=[{**SOURCE, "url": "", "title": "独立攻略"}])
        city = CityKnowledgeGraph("中国-北京市", self.repo)
        graph = city.graph
        self.assertIsInstance(graph, nx.Graph)
        self.assertEqual(set(nx.get_node_attributes(graph, "node_type").values()),
                         {"city", "zone", "poi", "tag", "source"})
        self.assertEqual(graph.nodes[a]["category"], "博物馆")
        self.assertEqual(graph.nodes[a]["mention_count"], 2)
        self.assertEqual(graph.nodes[a]["sources"], [SOURCE])
        for left, right, relation in (
            ("city:北京", "zone:北京:东城", "LOCATED_IN"), (a, "zone:北京:东城", "LOCATED_IN"),
            (c, "city:北京", "LOCATED_IN"), (a, "tag:历史", "HAS_TAG"),
            (a, "note:n1", "EVIDENCED_BY"), (a, b, "PAIRED_WITH"), (a, b, "NEAR_BY"),
        ):
            self.assertEqual(graph.edges[left, right, relation]["relation"], relation)
        self.assertEqual(graph.edges[a, b, "PAIRED_WITH"]["evidence_note_id"], "n1")
        self.assertEqual(graph.edges[a, b, "PAIRED_WITH"]["weight"], 3)
        stats = city.stats()
        self.assertEqual(stats["city"], "北京")
        self.assertEqual((stats["poi_count"], stats["zone_count"]), (3, 1))
        self.assertEqual((stats["paired_edge_count"], stats["nearby_edge_count"]), (1, 1))
        self.assertEqual(stats["top_hubs"][0], {"poi_key": a, "name": "故宫", "score": 6.89})
        data = city.to_echarts()
        self.assertEqual(set(data), {"city", "nodes", "edges", "categories", "stats"})
        self.assertEqual(data["stats"], stats)
        self.assertEqual(len(data["nodes"]), stats["node_count"])
        self.assertEqual(len(data["edges"]), stats["edge_count"])
        self.assertEqual(len(data["categories"]), 5)
        self.assertEqual({edge["label"] for edge in data["edges"]},
                         {"顺路推荐×3", "临近 1.11km", "位于", "标签", "来源"})
        self.assertTrue(all(node["itemStyle"]["color"] for node in data["nodes"]))
        self.assertNotIn("游记正文", str(data))

    def test_url_less_imports_with_the_same_title_keep_their_own_evidence(self):
        for index in (1, 2):
            ref = {"kind": "note", "title": "用户导入攻略", "url": "", "fetched_at": f"2026-05-0{index}"}
            self.repo.upsert_note({"city": "北京", "note_id": str(index), **ref})
            self.poi(f"景点{index}", sources=[ref])
        graph = CityKnowledgeGraph("北京", self.repo).graph
        for index in (1, 2):
            self.assertEqual(list(graph.neighbors(f"note:{index}")), [f"北京:景点{index}"])

    def test_distance_threshold_before_rounding_and_domestic_bounds(self):
        a = self.poi("原点", location=LOCATION)

        def offset(km):
            return self.poi(str(km), longitude=116.4, latitude=39.9 + math.degrees(km / 6371))

        close, inside, boundary, outside = offset(1), offset(2.999), offset(3), offset(3.001)
        bad = self.poi("境外", longitude=10, latitude=20)
        other = self.poi("无效", longitude=10, latitude=20.001)
        missing = self.poi("未知")
        graph = CityKnowledgeGraph("北京", self.repo).graph
        self.assertEqual(graph.edges[a, close, "NEAR_BY"]["distance_km"], 1)
        self.assertEqual(graph.edges[a, close, "NEAR_BY"]["weight"], 2)
        self.assertEqual(graph.edges[a, inside, "NEAR_BY"]["weight"], 0.5)
        self.assertEqual(graph.edges[a, boundary, "NEAR_BY"]["distance_km"], 3)
        for pair in ((a, outside), (bad, other), (a, missing)):
            self.assertFalse(graph.has_edge(*pair, "NEAR_BY"))

    def test_explicit_nearby_merges_without_losing_evidence_or_pair(self):
        a, b = self.paired()
        self.repo.upsert_edge("北京", b, a, "NEAR_BY", weight_delta=8, evidence_note_id="n2")
        self.repo.upsert_edge("北京", a, "北京:已删除", "PAIRED_WITH")
        graph = CityKnowledgeGraph("北京", self.repo)
        nearby = graph.graph.edges[a, b, "NEAR_BY"]
        self.assertEqual((nearby["weight"], nearby["distance_km"], nearby["evidence_note_id"]), (8, 1.11, "n2"))
        self.assertEqual(graph.stats()["nearby_edge_count"], 1)
        self.assertEqual(graph.stats()["paired_edge_count"], 1)
        self.assertNotIn("北京:已删除", graph.graph)

    def test_graph_endpoint_and_unchanged_city_detail(self):
        self.paired()
        app = FastAPI()
        app.include_router(knowledge.router, prefix="/api")
        app.dependency_overrides[knowledge.get_repository] = lambda: self.repo
        with TestClient(app) as client:
            response = client.get("/api/knowledge/cities/北京市/graph")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), CityKnowledgeGraph("北京", self.repo).to_echarts())
            self.assertEqual(client.get("/api/knowledge/cities/天津/graph").json()["stats"]["poi_count"], 0)
            self.assertEqual(set(client.get("/api/knowledge/cities/北京").json()), {"city", "pois", "edges", "notes"})


class RetrievalTests(IsolatedGraphCase):
    def retrieve(self, **kwargs):
        return retrieve_city_subgraph("北京市", repository=self.repo, **kwargs)

    def test_empty_city_and_zero_limit(self):
        empty = self.retrieve(weather_forecasts=["雷雨"])
        self.assertIsInstance(empty, GraphRAGContext)
        self.assertEqual((empty.selected_pois, empty.paired_routes, empty.zone_clusters), ([], [], {}))
        self.assertEqual((empty.weather_guidance, empty.prompt_text, empty.stats["poi_count"]), ("", "", 0))
        self.paired()
        self.assertEqual(self.retrieve(top_k_pois=0).prompt_text, "")
        self.assertEqual(self.retrieve(top_k_pairs=0).paired_routes, [])

    def test_preference_and_free_text_boost(self):
        self.poi("北海")
        self.poi("北海")
        self.poi("老街", tags=["美食"], category="街区", zone="西城", summary="胡同漫步", sources=[SOURCE])
        self.assertEqual(self.retrieve(top_k_pois=1).selected_pois[0]["name"], "北海")
        for kwargs in ({"preferences": ["美食"]}, {"preferences": ["街区"]}, {"free_text": "西城"},
                       {"free_text": "想在老街走走"}, {"preferences": ["胡同"]}):
            with self.subTest(kwargs=kwargs):
                self.assertEqual(self.retrieve(top_k_pois=1, **kwargs).selected_pois[0]["name"], "老街")

    def test_weather_formats_and_indoor_backup(self):
        self.poi("公园")
        self.poi("公园")
        self.poi("城市博物馆")
        clear = self.retrieve(weather_forecasts=["晴"])
        self.assertEqual((clear.selected_pois[0]["name"], clear.weather_guidance), ("公园", ""))
        self.assertEqual(self.retrieve(free_text="想逛博物馆").selected_pois[0]["name"], "城市博物馆")
        for forecast in (WeatherInfo(date="2026-10-19", night_weather="雷雨"),
                         {"day_weather": "小雪"}, "台风", "沙尘"):
            with self.subTest(forecast=forecast):
                context = self.retrieve(weather_forecasts=[forecast], top_k_pois=1)
                self.assertEqual(context.selected_pois[0]["name"], "城市博物馆")
                self.assertIn("室内", context.weather_guidance)
                self.assertIn(context.weather_guidance, context.prompt_text)

    def test_expansion_keeps_the_higher_ranked_poi_and_deduplicates_edges(self):
        a, b = self.paired()
        self.poi("景山", sources=[SOURCE])
        # The two preference matches lift this isolated candidate above 景山.
        self.poi("古街", tags=["建筑", "胡同"], sources=[SOURCE])
        options = dict(preferences=["历史", "建筑", "胡同"])
        self.assertEqual([p["name"] for p in self.retrieve(**options).selected_pois], ["古街", "故宫", "景山"])
        context = self.retrieve(**options, top_k_pois=2)
        self.assertEqual([p["name"] for p in context.selected_pois], ["古街", "故宫"])
        self.assertEqual([p["poi_key"] for p in context.nearby_pois], [b])
        self.assertEqual(context.zone_clusters, {"东城": ["故宫", "景山"]})
        self.assertEqual([r["relation"] for r in context.paired_routes], ["PAIRED_WITH"])
        self.assertEqual(context.paired_routes[0]["distance_km"], 1.11)
        for text in ("顺路备选", "共现×3", "片区分布", "东城", "错开高峰", "提前七天预约"):
            self.assertIn(text, context.prompt_text)
        self.assertEqual(context, self.retrieve(**options, top_k_pois=2))


class PlannerGraphTests(IsolatedGraphCase, unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        super().setUp()
        self.request = TripRequest(city="北京", travel_days=1, start_date="2026-10-19", end_date="2026-10-19",
                                   transportation="步行", accommodation="经济型", preferences=["历史"])
        self.result = TripPlan(city="北京", start_date=self.request.start_date, end_date=self.request.end_date,
                               overall_suggestions="", days=[day(attractions=[
                                   attraction("故宫", sources=[{**SOURCE, "url": "https://model.invalid"}]),
                                   attraction("景山"),
                               ])])
        self.llm = SimpleNamespace(ainvoke=AsyncMock(return_value=LLMResponse(self.result.model_dump_json())))
        self.maps = SimpleNamespace(aget_weather=AsyncMock(return_value=[
            WeatherInfo(date="2026-10-19", day_weather="雨")]), asearch_poi=AsyncMock(return_value=[]))
        self.collect = self.enterContext(patch("app.services.xhs_service.search_xhs_attractions", return_value="景山"))

    def prompt(self):
        return self.llm.ainvoke.await_args.args[0][1]["content"]

    async def test_recall_prompt_metrics_verified_sources_and_live_precedence(self):
        self.paired()
        live = {**SOURCE, "kind": "amap", "url": "https://example.invalid/live"}
        live_location = {"longitude": 116.39, "latitude": 39.92}

        def collect(city, keywords, language, evidence, *, repository):
            evidence["景山"] = {"name_zh": "景山公园", "sources": [live], "location": live_location}
            return "景山"

        self.collect.side_effect = collect
        planner = DomesticTripPlanner(self.llm, self.maps, knowledge_repository=self.repo)
        result = await planner.plan_trip(self.request)
        self.assertIs(self.collect.call_args.kwargs["repository"], self.repo)
        for phrase in ("【城市知识图谱推荐子图与顺路组合】", "共现×3", "提前七天预约", "天气适配建议"):
            self.assertIn(phrase, self.prompt())
        self.assertIn("graph_rag", planner.last_metrics.stage_ms)
        self.assertEqual(planner.last_metrics.graph_rag_hits, {"北京": 2})
        first, second = result.days[0].attractions
        self.assertEqual([ref.model_dump() for ref in first.sources], [SOURCE])
        self.assertEqual((first.name_zh, first.location.model_dump()), ("故宫", LOCATION))
        self.assertEqual([ref.model_dump() for ref in second.sources], [live])
        self.assertEqual((second.name_zh, second.location.model_dump()), ("景山公园", live_location))

    async def test_default_repository_is_scoped_by_city_and_configured_path(self):
        self.paired()
        request = self.request.model_copy(update={"travel_days": 2, "end_date": "2026-10-20"})
        request.cities.append(request.cities[0].model_copy(update={"city": "天津"}))
        second = day(attractions=[attraction("故宫")])
        second.day_index, second.date, second.city = 1, request.end_date, "天津"
        self.result.days.append(second)
        self.result.end_date = request.end_date
        self.llm.ainvoke.return_value = LLMResponse(self.result.model_dump_json())
        planner = DomesticTripPlanner(self.llm, self.maps)
        plan = await planner.plan_trip(request)
        self.assertEqual(planner.last_metrics.graph_rag_hits, {"北京": 2, "天津": 0})
        self.assertEqual(self.prompt().count("【城市知识图谱推荐子图与顺路组合】"), 1)
        self.assertEqual(plan.days[1].attractions[0].sources, [])

    async def test_absent_unconfigured_database_is_never_initialized(self):
        os.environ.pop("APP_DB_PATH", None)
        missing = self.root / "absent.db"
        with patch("app.planner.pipeline.get_default_db_path", return_value=missing), \
             patch("app.planner.pipeline.KnowledgeRepository") as constructor:
            planner = DomesticTripPlanner(self.llm, self.maps)
            result = await planner.plan_trip(self.request)
            constructor.assert_not_called()
        self.assertFalse(missing.exists())
        self.assertEqual(planner.last_metrics.graph_rag_hits, {"北京": 0})
        self.assertNotIn("【城市知识图谱推荐子图与顺路组合】", self.prompt())
        self.assertEqual(result.days[0].attractions[0].sources, [])

    async def test_graph_failure_preserves_regular_planning(self):
        with patch.object(self.repo, "list_pois", side_effect=OSError("offline")):
            planner = DomesticTripPlanner(self.llm, self.maps, self.repo)
            result = await planner.plan_trip(self.request)
        self.assertEqual(result.city, "北京")
        self.assertIn("graph_rag:北京", planner.last_metrics.fallbacks)
        self.assertEqual(planner.last_metrics.graph_rag_hits, {"北京": 0})


class TripGraphTests(unittest.TestCase):
    def setUp(self):
        trip_day = day(
            attractions=[attraction("故宫", sources=[SOURCE, SOURCE], reservation_required=True,
                                    reservation_tips="实名预约"),
                         attraction("景山", travel_minutes=18, sources=[SOURCE]), attraction("北海")],
            warnings=[{"code": "closed", "message": "闭馆", "attraction_index": 0},
                      {"code": "crowd", "message": "排队", "attraction_index": 0},
                      {"code": "late", "message": "行程偏晚"}],
            hotel={"name": "客栈"}, meals=[{"type": "lunch", "name": "面馆"}],
        )
        self.trip = TripPlan(city="北京", start_date=trip_day.date, end_date=trip_day.date,
                             days=[trip_day], overall_suggestions="")
        self.graph = build_knowledge_graph(self.trip)
        self.nodes = {node["id"]: node for node in self.graph["nodes"]}
        self.first = self.nodes["attr_0_0_故宫"]

    def test_route_labels_and_localization(self):
        self.assertEqual(set(self.graph), {"nodes", "edges", "categories"})
        for lang, expected in (("zh", "路程 18分钟"), ("en-US", "Travel 18 min"), ("ja", "移動 18分")):
            graph = build_knowledge_graph(self.trip, lang)
            routes = [edge for edge in graph["edges"] if edge.get("edge_type") == "route"]
            self.assertEqual((routes[0]["source"], routes[0]["target"]), ("attr_0_0_故宫", "attr_0_1_景山"))
            self.assertEqual((routes[0]["travel_minutes"], routes[0]["label"]), (18, expected))
            self.assertIsNone(routes[1]["travel_minutes"])
            if lang == "zh":
                self.assertEqual(routes[1]["label"], "下一站")

    def test_warning_annotation_and_targets(self):
        self.assertTrue(self.first["has_warning"])
        self.assertEqual(self.first["warnings"], ["闭馆", "排队"])
        self.assertEqual(self.first["itemStyle"]["borderColor"], "#FF4D4F")
        self.assertEqual(self.first["itemStyle"]["borderWidth"], 3)
        self.assertFalse(self.nodes["attr_0_1_景山"]["has_warning"])
        edges = [e for e in self.graph["edges"] if e.get("edge_type") == "warning"]
        self.assertCountEqual([e["source"] for e in edges], [self.first["id"], self.first["id"], "day_0"])
        for edge in edges:
            risk = self.nodes[edge["target"]]
            self.assertEqual(self.graph["categories"][risk["category"]]["name"], "风险提醒")
            self.assertEqual(risk["itemStyle"]["color"], "#FF4D4F")

    def test_evidence_and_linkage_survive_response_validation(self):
        response = TripPlanResponse(success=True, data=self.trip, graph_data=self.graph)
        self.assertEqual(response.model_dump(mode="json")["graph_data"], self.graph)
        self.assertEqual(self.nodes["day_0"]["date"], self.trip.start_date)
        for node in self.nodes.values():
            if node["node_type"] in {"day", "attraction", "meal", "hotel"}:
                self.assertEqual(node["day_index"], 0)
        self.assertEqual(self.first["attraction_index"], 0)
        self.assertEqual(self.first["location"], self.trip.days[0].attractions[0].location.model_dump())
        self.assertTrue(self.first["reservation_required"])
        self.assertEqual(self.first["reservation_tips"], "实名预约")
        self.assertEqual(self.first["sources_count"], 1)
        sources = [node for node in self.nodes.values() if node["node_type"] == "source"]
        self.assertEqual(len(sources), 1)
        self.assertEqual(sources[0]["itemStyle"]["color"], "#13C2C2")
        edges = [e for e in self.graph["edges"] if e.get("edge_type") == "evidence"]
        self.assertEqual(len(edges), 2)
        for edge in edges:
            self.assertEqual((edge["target"], edge["relation"]), (sources[0]["id"], "EVIDENCED_BY"))
            self.assertEqual((edge["label"], edge["url"], edge["kind"]), ("来源", SOURCE["url"], "xhs"))

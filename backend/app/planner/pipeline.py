"""国内行程规划：并发采集、生成、验证与来源回填。"""

import asyncio
import inspect
import json
import os
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from time import perf_counter

import httpx
from anthropic import APITimeoutError as AnthropicTimeout
from loguru import logger
from openai import APITimeoutError as OpenAITimeout

from ..knowledge_graph.retriever import GraphRAGContext, retrieve_city_subgraph
from ..models.schemas import SourceReference, TripPlan, TripRequest
from ..services.amap_service import get_amap_service
from ..services.geo import is_domestic
from ..services.knowledge_ingestion import poi_evidence
from ..services.llm_service import LLMResponse, get_llm
from ..services.xhs_service import CityEvidence
from ..storage.database import get_default_db_path
from ..storage.knowledge_repository import KnowledgeRepository, merge_sources
from .candidates import CandidateRegistry, amap_evidence, classify_poi_role, is_attraction_poi
from .intent import PlanningBrief, parse_planning_intent
from .prompts import (PLANNER_SYSTEM_PROMPT, build_planner_user_prompt,
                      format_hotel_context, format_weather_context)
from .response_parser import parse_trip_plan, repair_json_with_llm
from .route_optimizer import optimize_plan_routes


@dataclass
class PlanningMetrics:
    total_ms: int = 0
    stage_ms: dict[str, int] = field(default_factory=dict)
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    llm_latency_ms: int = 0
    fallbacks: list[str] = field(default_factory=list)
    graph_rag_hits: dict[str, int] = field(default_factory=dict)
    route_distance_before_km: float = 0.0
    route_distance_after_km: float = 0.0
    route_saved_km: float = 0.0

    def record(self, response: LLMResponse) -> None:
        self.prompt_tokens += response.prompt_tokens
        self.completion_tokens += response.completion_tokens
        self.total_tokens += response.total_tokens
        self.llm_latency_ms += response.latency_ms

    @contextmanager
    def stage(self, name: str):
        started = perf_counter()
        try:
            yield
        finally:
            self.stage_ms[name] = round((perf_counter() - started) * 1000)


async def _progress(callback, stage: str, message: str, percent: int):
    if callback:
        result = callback(stage, message, percent)
        if inspect.isawaitable(result):
            await result


async def _gather_collectors(*operations):
    """认证失败时取消同批剩余查询，防止任务结束后仍在更新指标。"""
    tasks = [asyncio.create_task(operation) for operation in operations]
    try:
        return await asyncio.gather(*tasks)
    except BaseException:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise


async def _memory(request: TripRequest, metrics: PlanningMetrics) -> str:
    user_id = (request.user_id or "").strip()
    if user_id and os.getenv("ENABLE_USER_MEMORY", "false").lower() == "true":
        try:
            from ..memory import MemoryManager
            return await MemoryManager.get_instance().build_prompt_snippet(user_id)
        except Exception:
            metrics.fallbacks.append("memory")
    return ""


def _attach_evidence(plan: TripPlan, request: TripRequest, evidence: dict | CandidateRegistry) -> None:
    registry = evidence
    if isinstance(evidence, dict):
        registry = CandidateRegistry()
        for city, items in evidence.items():
            for name, item in items.items():
                registry.register_evidence(city, name, item)

    itinerary = [stay.city for stay in request.cities for _ in range(stay.days)]
    loop = plan.route_mode == "regional_loop" or plan.scope in ("province", "region")
    for index, day in enumerate(plan.days):
        if not day.city:
            day.city = itinerary[min(index, len(itinerary) - 1)]
        cross = loop or (len(request.cities) == 1 and day.city not in itinerary)

        def attach(stop, role):
            item = registry.match(stop.name, day.city, role=role, cross_region=cross)
            stop.poi_id = item.poi_id if item else ""
            stop.sources = [SourceReference.model_validate(ref) for ref in item.sources] if item else []
            if item and item.location:
                stop.location = item.location.model_copy()
            return item

        for attraction in day.attractions:
            item = attach(attraction, "attraction")
            attraction.name_zh = item.name_zh if item else ""
            attraction.ticket_price_source = "estimated"
        if day.hotel:
            attach(day.hotel, "hotel")
        for meal in day.meals:
            attach(meal, "meal")
    if not plan.cities:
        plan.cities = list(dict.fromkeys(day.city for day in plan.days)) if loop else [s.city for s in request.cities]


def _log_search(stage, term, region, city_limit, raw_hits, accepted_hits):
    logger.bind(stage=stage, term=term, region=region, city_limit=city_limit, raw_hits=raw_hits,
                accepted_hits=accepted_hits).info(
        "stage={} term={} region={} city_limit={} raw_hits={} accepted_hits={}",
        stage, term, region, city_limit, raw_hits, accepted_hits,
    )


def _guide_candidates(text, collected, evidence, allow_shopping):
    """Filter cached JSON lines as well as newly collected evidence. Preserve free-form guide text."""
    lines = []
    rejected = set()
    for line in (text or "").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            row = None
        name = row.get("name") if isinstance(row, dict) else None
        if name and not is_attraction_poi(name, row.get("category") or "", allow_shopping=allow_shopping):
            rejected.add(name)
            continue
        lines.append(line)
    accepted = 0
    for name, item in collected.items():
        if name in rejected or not is_attraction_poi(name, allow_shopping=allow_shopping):
            continue
        accepted += 1
        if name in evidence:
            existing = evidence[name]
            existing["sources"] = merge_sources(existing.get("sources", []), item.get("sources", []))
            if not existing.get("location") and item.get("location"):
                existing["location"] = item["location"]
        else:
            evidence[name] = item
    return lines, accepted


def _focus_candidates(city, terms, results, brief, city_limit):
    lines, candidates = [], []
    seen = set()
    now = datetime.now(timezone.utc).isoformat()
    for term, hits in zip(terms, results):
        accepted = 0
        for hit in hits or []:
            if not is_domestic(hit.location.longitude, hit.location.latitude):
                continue
            role = classify_poi_role(hit, allow_shopping="购物" in brief.activities)
            if role == "other" or role == "hotel" or (role == "hub" and term not in (brief.origin_hub, brief.destination_hub)):
                continue
            if role == "meal" and not any(word in term for word in ("美食", "早茶", "餐", "小吃")):
                continue
            accepted += 1
            if (hit.name, hit.id) in seen:
                continue
            seen.add((hit.name, hit.id))
            item = amap_evidence(hit, now)
            candidates.append((hit.name, dict(item, role=role)))
            lines.append(json.dumps({"重点": term, "role": role, "name": hit.name, "address": hit.address,
                                     "city": hit.cityname, "category": hit.type, "location": item["location"]},
                                    ensure_ascii=False))
        _log_search("focus", term, city, city_limit, len(hits or []), accepted)
    return lines, candidates


class DomesticTripPlanner:
    def __init__(self, llm=None, amap_service=None, knowledge_repository: KnowledgeRepository | None = None,
                 *, intent_llm=None):
        self.intent_llm = intent_llm
        self.llm = llm if llm is not None else get_llm()
        self.amap_service = amap_service if amap_service is not None else get_amap_service()
        self.knowledge_repository = knowledge_repository
        self.last_metrics: PlanningMetrics | None = None

    def _retrieve_graph(self, city: str, request: TripRequest, forecasts: list, allow_shopping: bool) -> GraphRAGContext:
        repository = self.knowledge_repository
        if repository is None:
            # A real collection initializes SQLite. Read-only recall should never
            # create the application DB when the collector was replaced or skipped.
            if not get_default_db_path().is_file():
                return GraphRAGContext(city)
            repository = KnowledgeRepository(read_only=True)
        return retrieve_city_subgraph(
            city, preferences=request.preferences, weather_forecasts=forecasts, allow_shopping=allow_shopping,
            free_text=request.free_text_input or "", repository=repository,
        )

    async def _collect_city(self, city: str, request: TripRequest, evidence: CityEvidence, metrics: PlanningMetrics,
                            brief: PlanningBrief):
        from ..services.xhs_service import XHSCookieExpiredError, search_xhs_attractions

        keywords = request.preferences[0] if request.preferences else "景点"
        language = (request.language or "zh").strip().lower().split("-")[0]
        hotel_query = request.accommodation or "酒店"
        if not any(word in hotel_query for word in ("酒店", "宾馆", "民宿", "旅舍")):
            hotel_query += "酒店"

        async def collect(kind, operation):
            try:
                data = await operation
                if data:
                    return data
            except XHSCookieExpiredError:
                raise
            except Exception as exc:
                logger.warning("Collector failed kind={} error={}", kind, type(exc).__name__)
            metrics.fallbacks.append(f"{kind}:{city}")
            return None

        options = {"repository": self.knowledge_repository} if self.knowledge_repository is not None else {}
        regional = brief.route_mode == "regional_loop" or brief.scope != "city"
        shopping = "购物" in brief.activities
        terms = brief.spot_queries[:10 if regional else 4]
        queries = brief.guide_queries[:3] if regional else ["购物" if shopping else keywords]
        guides = [CityEvidence() for _ in queries]

        async def focus(term):
            kwargs = {"citylimit": False} if regional else {}
            return await self.amap_service.asearch_poi(term, city, limit=4, **kwargs)

        forecasts, hotels, texts, *focused = await _gather_collectors(
            collect("weather", self.amap_service.aget_weather(city)),
            collect("hotels", self.amap_service.asearch_poi(hotel_query, city, limit=5)),
            _gather_collectors(*(
                collect("attractions", asyncio.to_thread(search_xhs_attractions, city, query, language, guide, **options))
                for query, guide in zip(queries, guides)
            )),
            *(collect("focus", focus(term)) for term in terms),
        )
        lines = []
        for term, text, guide in zip(queries, texts, guides):
            rows, accepted = _guide_candidates(text, guide, evidence, shopping)
            lines.extend(rows)
            _log_search("xhs", term, city, False, len(guide), accepted)
            if guide.notice:
                evidence.notice = guide.notice
        if evidence.notice:
            metrics.fallbacks.append(f"xhs:{city}")

        focus_lines, candidates = _focus_candidates(city, terms, focused, brief, not regional)
        if focus_lines:
            lines = ["【备注重点候选 · 高德核验】", *focus_lines, *lines]
        verified_hotels = []
        now = datetime.now(timezone.utc).isoformat()
        for hit in hotels or []:
            if (classify_poi_role(hit) == "hotel"
                    and is_domestic(hit.location.longitude, hit.location.latitude)):
                verified_hotels.append(hit)
                candidates.append((hit.name, dict(amap_evidence(hit, now), role="hotel")))
        return (
            "\n".join(dict.fromkeys(lines)) or f"{city}暂无景点采集结果，请仅推荐有把握的真实景点。",
            forecasts or [], format_hotel_context(city, verified_hotels), candidates,
        )

    async def _generate(self, messages, timeout: float, metrics: PlanningMetrics) -> str:
        options = dict(temperature=0.2, timeout=timeout)
        if getattr(self.llm, "provider", "openai-compatible") == "anthropic":
            options["max_tokens"] = 8192
        else:
            options["response_format"] = {"type": "json_object"}

        async def invoke():
            if not hasattr(self.llm, "ainvoke"):
                return await asyncio.to_thread(self.llm.invoke, messages, **options)
            response = await self.llm.ainvoke(messages, **options)
            metrics.record(response)
            return response.content

        try:
            return await asyncio.wait_for(invoke(), timeout)
        except (asyncio.TimeoutError, TimeoutError, httpx.TimeoutException, OpenAITimeout, AnthropicTimeout):
            metrics.fallbacks.append("timeout_retry")
            logger.warning("Planner timed out after {}s, retrying once", timeout)
            return await asyncio.wait_for(invoke(), timeout)

    async def plan_trip(self, request: TripRequest, progress_callback=None) -> TripPlan:
        started = perf_counter()
        metrics = PlanningMetrics()
        try:
            if not request.cities:
                raise ValueError("请至少选择一个目的地城市。")
            timeout = float(os.getenv("TRIP_PLANNER_TIMEOUT", "180"))
            with metrics.stage("intent"):
                brief = await parse_planning_intent(request, self.intent_llm)
                registry = CandidateRegistry(allow_shopping="购物" in brief.activities)
            # 同一城市重复停留时复用采集结果，行程中的停留顺序仍以请求为准。
            evidence = {stay.city: CityEvidence() for stay in request.cities}
            await _progress(progress_callback, "attraction_search", "正在并行查询景点、天气和酒店...", 15)
            with metrics.stage("collect"):
                results = await _gather_collectors(*(
                    self._collect_city(city, request, items, metrics, brief) for city, items in evidence.items()
                ))
            attractions, weather, hotels, graph_context = {}, {}, {}, {}
            with metrics.stage("graph_rag"):
                for city, result in zip(evidence, results):
                    attractions[city], forecasts, hotels[city], candidates = result
                    weather[city] = format_weather_context(city, forecasts)
                    metrics.graph_rag_hits[city] = 0
                    try:
                        context = await asyncio.to_thread(
                            self._retrieve_graph, city, request, forecasts, registry.allow_shopping,
                        )
                        for name, item in poi_evidence(context.selected_pois).items():
                            evidence[city].setdefault(name, item)
                        graph_context[city] = context.prompt_text
                        metrics.graph_rag_hits[city] = len(context.selected_pois)
                    except Exception as exc:
                        logger.warning("Graph retrieval failed city={} error={}", city, type(exc).__name__)
                        metrics.fallbacks.append(f"graph_rag:{city}")
                    for name, item in evidence[city].items():
                        registry.register_evidence(city, name, item)
                    for name, item in candidates:
                        registry.register_evidence(city, name, item)

            await _progress(progress_callback, "weather_search", "正在整理各城市天气预报...", 65)
            await _progress(progress_callback, "hotel_search", "正在汇总住宿建议与出行偏好...", 75)
            with metrics.stage("memory"):
                memory = await _memory(request, metrics)
            prompt = build_planner_user_prompt(request, attractions, weather, hotels, memory,
                                               graph_context=graph_context, brief=brief)
            messages = [
                {"role": "system", "content": PLANNER_SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ]
            await _progress(progress_callback, "planning", "正在生成旅行计划...", 85)
            with metrics.stage("llm"):
                raw = await self._generate(messages, timeout, metrics)
            with metrics.stage("parse"):
                try:
                    plan = parse_trip_plan(raw, request)
                except ValueError:
                    if not hasattr(self.llm, "ainvoke"):
                        raise
                    metrics.fallbacks.append("json_repair")
                    fixed = await asyncio.wait_for(
                        repair_json_with_llm(
                            self.llm, raw, timeout=timeout, on_response=metrics.record, request=request,
                        ), timeout
                    )
                    plan = parse_trip_plan(fixed, request)
                plan.scope, plan.route_mode = brief.scope, brief.route_mode
                plan.planning_brief = brief.model_dump()
                _attach_evidence(plan, request, registry)
                plan.focus_notes = (request.free_text_input or "").strip()
                plan.collection_notices = [items.notice for items in evidence.values() if items.notice]
            with metrics.stage("route_optimize"):
                plan, route_stats = optimize_plan_routes(plan)
                metrics.route_distance_before_km = route_stats["before_km"]
                metrics.route_distance_after_km = route_stats["after_km"]
                metrics.route_saved_km = route_stats["saved_km"]
            return plan
        finally:
            metrics.total_ms = round((perf_counter() - started) * 1000)
            self.last_metrics = metrics
            summary = asdict(metrics)
            logger.bind(planning_metrics=summary).info("Domestic planning metrics {}", summary)

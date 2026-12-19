"""国内行程规划：并发采集、生成、验证与来源回填。"""

import asyncio
import inspect
import json
import math
import os
from contextlib import contextmanager
from contextvars import ContextVar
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
from ..services.domestic_trip_service import recalculate_budget
from ..services.geo import is_domestic
from ..services.knowledge_ingestion import poi_evidence
from ..services.llm_service import LLMResponse, get_llm
from ..services.xhs_service import CityEvidence
from ..storage.database import get_default_db_path
from ..storage.knowledge_repository import KnowledgeRepository, merge_sources
from .candidates import CandidateRegistry, amap_evidence, classify_poi_role, is_attraction_poi
from .assembler import assemble_trip_plan, add_tradeoffs, plan_weather
from .critic import apply_patches, check_plan_violations, critic_messages, quick_repair
from .grounded import MapQueries, grounded_recall
from .intent import PlanningBrief, parse_planning_intent
from .prompts import (draft_messages, build_planner_user_prompt,
                      format_hotel_context, format_weather_context)
from .response_parser import parse_json_object, repair_json_with_llm
from .geo_verify import verify_and_relocate_plan_locations
from .route_optimizer import optimize_plan_routes
from .skeleton import build_route_skeleton


@dataclass
class PlanningMetrics:
    total_ms: int = 0
    stage_ms: dict[str, int] = field(default_factory=dict)
    stage_tokens: dict[str, int] = field(default_factory=dict)
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    llm_latency_ms: int = 0
    fallbacks: list[str] = field(default_factory=list)
    graph_rag_hits: dict[str, int] = field(default_factory=dict)
    route_distance_before_km: float = 0.0
    route_distance_after_km: float = 0.0
    route_saved_km: float = 0.0
    skeleton_days: int = 0
    verified_legs: int = 0
    violations_before: int = 0
    violations_after: int = 0
    violation_codes: list[str] = field(default_factory=list)
    quick_fixes: int = 0
    critic_triggered: bool = False
    critic_fixes: int = 0
    budget_total: float = 0

    def record(self, response: LLMResponse) -> None:
        self.prompt_tokens += getattr(response, "prompt_tokens", 0)
        self.completion_tokens += getattr(response, "completion_tokens", 0)
        self.total_tokens += getattr(response, "total_tokens", 0)
        self.llm_latency_ms += getattr(response, "latency_ms", 0)

    @contextmanager
    def stage(self, name: str):
        started = perf_counter()
        previous_tokens = self.total_tokens
        try:
            yield
        finally:
            self.stage_ms[name] = round((perf_counter() - started) * 1000)
            if name != "llm":
                self.stage_tokens[name] = self.total_tokens - previous_tokens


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
        self._metrics = ContextVar("planning_metrics", default=None)
        self._last_completed = None

    @property
    def last_metrics(self) -> PlanningMetrics | None:
        return self._metrics.get() or self._last_completed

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
                            brief: PlanningBrief, maps: MapQueries):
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
        terms = list(dict.fromkeys([*brief.spot_queries[:10 if regional else 4],
                                    *brief.priority_spots[:6], *brief.activities[:4]]))
        queries = brief.guide_queries[:3] if regional else ["购物" if shopping else keywords]
        guides = [CityEvidence() for _ in queries]
        usage = []
        for guide in guides:
            guide.geocoder = maps.geocode_from_worker
            guide.search_poi = maps.search_from_worker
            guide.usage = usage.append

        async def guide_search(query, guide):
            return await asyncio.to_thread(search_xhs_attractions, city, query, language, guide, **options)

        async def focus(term):
            kwargs = {"citylimit": False} if regional else {}
            return await maps.call("asearch_poi", term, city, limit=4, **kwargs)

        forecasts, hotels, texts, *focused = await _gather_collectors(
            collect("weather", maps.call("aget_weather", city)) if not regional else asyncio.sleep(0, result=[]),
            collect("hotels", maps.call("asearch_poi", hotel_query, city, limit=5)) if not regional else asyncio.sleep(0, result=[]),
            _gather_collectors(*(
                collect("attractions", guide_search(query, guide))
                for query, guide in zip(queries, guides)
            )),
            *(collect("focus", focus(term)) for term in terms),
        )
        for response in usage:
            metrics.record(response)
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
                candidates.append((hit.name, dict(amap_evidence(hit, now), role="hotel", zones=[city])))
        return (
            "\n".join(dict.fromkeys(lines)) or f"{city}暂无景点采集结果，请仅推荐有把握的真实景点。",
            forecasts or [], format_hotel_context(city, verified_hotels), candidates,
        )

    async def _generate(self, messages, deadline, metrics, *, max_tokens=None, retry=True):
        options = dict(temperature=0.2)
        if getattr(self.llm, "provider", "openai-compatible") == "anthropic":
            options["max_tokens"] = max_tokens or 8192
        else:
            options["response_format"] = {"type": "json_object"}
            if max_tokens:
                options["max_tokens"] = max_tokens

        async def invoke():
            if not hasattr(self.llm, "ainvoke"):
                return await asyncio.to_thread(self.llm.invoke, messages, **options)
            response = await self.llm.ainvoke(messages, **options)
            metrics.record(response)
            if not (response.content or "").strip():
                logger.warning(
                    "Planner LLM returned empty content finish_reason={} completion_tokens={} reasoning_tokens={}",
                    response.finish_reason, response.completion_tokens, response.reasoning_tokens,
                )
            return response.content

        for attempt in range(2):
            remaining = deadline - perf_counter()
            if remaining <= 0:
                raise TimeoutError("旅行规划超时")
            options["timeout"] = math.ceil(remaining)
            # Reserve a portion of the same deadline for a single transient retry.
            limit = remaining * .75 if retry and not attempt else remaining
            try:
                return await asyncio.wait_for(invoke(), limit)
            except (TimeoutError, httpx.TimeoutException, OpenAITimeout, AnthropicTimeout):
                if attempt or not retry or deadline <= perf_counter():
                    raise
                metrics.fallbacks.append("timeout_retry")

    async def _graphs(self, cities, request, weather, registry, graph, metrics, evidence=None):
        for city in dict.fromkeys(cities):
            if city in graph:
                continue
            metrics.graph_rag_hits[city] = 0
            try:
                context = await asyncio.to_thread(
                    self._retrieve_graph, city, request, weather.get(city, []), registry.allow_shopping)
                for name, item in poi_evidence(context.selected_pois).items():
                    if not evidence or name not in evidence.get(city, {}):
                        registry.register_evidence(city, name, item)
                graph[city] = context.prompt_text
                metrics.graph_rag_hits[city] = len(context.selected_pois)
            except Exception as exc:
                logger.warning("Graph retrieval failed city={} error={}", city, type(exc).__name__)
                metrics.fallbacks.append(f"graph_rag:{city}")

    async def plan_trip(self, request: TripRequest, progress_callback=None) -> TripPlan:
        started = perf_counter()
        total_budget = float(os.getenv("TRIP_PLANNER_TIMEOUT", "180"))
        deadline = started + total_budget
        metrics = PlanningMetrics()
        self._metrics.set(metrics)
        try:
            async with asyncio.timeout(total_budget):
                return await self._run(request, progress_callback, deadline, metrics)
        finally:
            metrics.total_ms = round((perf_counter() - started) * 1000)
            self._last_completed = metrics
            summary = asdict(metrics)
            logger.bind(planning_metrics=summary).info("Domestic planning metrics {}", summary)

    async def _run(self, request, progress, deadline, metrics):
        if not request.cities:
            raise ValueError("请至少选择一个目的地城市。")
        maps = MapQueries(self.amap_service, deadline)
        await _progress(progress, "intent_analysis", "正在分析目的地、重点和出行限制…", 12)
        with metrics.stage("intent"):
            brief = await parse_planning_intent(request, self.intent_llm, on_response=metrics.record)
            registry = CandidateRegistry(allow_shopping="购物" in brief.activities)
        evidence = {stay.city: CityEvidence() for stay in request.cities}
        await _progress(progress, "attraction_search", "正在采集攻略和核验重点地点…", 18)
        with metrics.stage("collect"):
            results = await _gather_collectors(*(
                self._collect_city(city, request, items, metrics, brief, maps) for city, items in evidence.items()
            ))
        attractions, weather, hotels, graph = {}, {}, {}, {}
        with metrics.stage("graph_rag"):
            for city, result in zip(evidence, results):
                attractions[city], forecasts, hotels[city], candidates = result
                if brief.route_mode != "regional_loop" and brief.scope == "city":
                    weather[city] = forecasts
                for name, item in [*evidence[city].items(), *candidates]:
                    registry.register_evidence(city, name, item)
            places = list(evidence)
            if brief.route_mode == "regional_loop" or brief.scope != "city":
                places += brief.requested_spots[:10]
            await self._graphs(places, request, weather, registry, graph, metrics, evidence)
        with metrics.stage("memory"):
            memory = await _memory(request, metrics)
        prompt = build_planner_user_prompt(
            request, {city: rows[:5000] for city, rows in attractions.items()},
            {city: format_weather_context(city, weather.get(city, [])) for city in evidence},
            hotels, memory, graph_context=graph, brief=brief)
        prompt += "".join("\n" + context for city, context in graph.items() if city not in evidence and context)

        async def generate(messages):
            with metrics.stage("llm"):
                return await self._generate(messages, deadline, metrics)

        async def repair(raw):
            if not hasattr(self.llm, "ainvoke"):
                raise ValueError("行程 JSON 无效")
            metrics.fallbacks.append("json_repair")
            return await repair_json_with_llm(self.llm, raw, timeout=deadline-perf_counter(),
                                              on_response=metrics.record, request=request)

        await _progress(progress, "route_skeleton", "正在核验关键车程并拆分每日路线…", 38)
        with metrics.stage("skeleton"):
            route = await build_route_skeleton(request, brief, prompt, registry, maps, generate, repair)

        if isinstance(route, TripPlan):
            # Legacy providers can return the entire trip on the first call.
            await _progress(progress, "planning", "正在校验行程和来源…", 80)
            with metrics.stage("parse"):
                plan = route
                plan.scope, plan.route_mode = brief.scope, brief.route_mode
                plan.planning_brief = brief.model_dump()
                _attach_evidence(plan, request, registry)
                plan.weather_info = plan_weather(plan.days, weather)
                plan.focus_notes = (request.free_text_input or "").strip()
                plan.collection_notices = []
        else:
            metrics.skeleton_days = len(route.days)
            metrics.verified_legs = sum(d.verified_distance_km is not None for d in route.days)
            await _progress(progress, "accommodation_search", "正在按夜宿地、游玩片区查询酒店、餐饮与子景点…", 55)
            with metrics.stage("grounded_recall"):
                await grounded_recall(route, brief, registry, maps, weather)
                await _progress(progress, "weather_search", "正在匹配途经城市的实际预报和攻略…", 67)
                places = [*route.cities, *(d.zone for d in route.days if d.sub_attraction_queries)]
                await self._graphs(places, request, weather, registry, graph, metrics)
            await _progress(progress, "planning", "正在安排每日游览和餐饮…", 75)
            with metrics.stage("draft"):
                raw = await self._generate(draft_messages(request, brief, route, registry, weather, graph, memory),
                                           deadline, metrics)
            with metrics.stage("parse"):
                def assemble(text):
                    return assemble_trip_plan(parse_json_object(text), request, brief, route, registry, weather)

                try:
                    plan = assemble(raw)
                except ValueError:
                    plan = assemble(await repair(raw))
            await _progress(progress, "plan_repair", "正在检查重复景点、住宿和重点需求…", 86)
            with metrics.stage("critic"):
                plan = await self._repair_plan(plan, request, brief, route, registry, metrics, deadline)

        plan.collection_notices.extend(items.notice for items in evidence.values() if items.notice)
        with metrics.stage("geo_verify"):
            await verify_and_relocate_plan_locations(plan, self.amap_service)
        with metrics.stage("route_optimize"):
            plan, stats = optimize_plan_routes(plan)
            metrics.route_distance_before_km = stats["before_km"]
            metrics.route_distance_after_km = stats["after_km"]
            metrics.route_saved_km = stats["saved_km"]
        with metrics.stage("budget"):
            recalculate_budget(plan)
            metrics.budget_total = plan.budget.total
        return plan

    async def _repair_plan(self, plan, request, brief, route, registry, metrics, deadline):
        def check():
            return check_plan_violations(plan, request, brief, route, registry)

        metrics.violations_before = len(check())
        quick_repair(plan, brief, registry)
        issues = check()
        metrics.quick_fixes = max(0, metrics.violations_before - len(issues))
        if deadline - perf_counter() >= 15 and any(v.repairable and v.severity == "error" for v in issues):
            metrics.critic_triggered = True
            try:
                raw = await self._generate(critic_messages(plan, issues, registry),
                                           min(deadline-1, perf_counter()+25), metrics, retry=False)
                plan = apply_patches(plan, json.loads(raw), request, brief, route, registry)
                metrics.critic_fixes = len(issues) - len(check())
            except Exception as exc:
                logger.warning("Optional critic failed error={}", type(exc).__name__)
                metrics.fallbacks.append("critic")
        reasons = list(plan.planning_brief["tradeoffs"])
        for day in plan.days:
            if not day.attractions and day.day_type in ("sightseeing", "mixed"):
                day.day_type = "transfer" if day.is_transfer_day else "rest"
                day.description = "保留转场时间" if day.is_transfer_day else "自由休整"
                reasons.append(f"第{day.day_index+1}天没有可核验的游览点，改为{day.description}，可临行前补充同区景点。")
        remaining = check()
        for violation in remaining:
            if violation.code == "UNADDRESSED_FOCUS":
                goal = violation.message.removeprefix("未落实或解释")
                reasons.append(f"{goal}未排入本次路线，现有行程未能兼顾，建议另留一天或替换同区游览项目。")
            else:
                plan.collection_notices.append(violation.message)
        add_tradeoffs(plan, reasons)
        metrics.violation_codes = [v.code for v in check()]
        metrics.violations_after = len(metrics.violation_codes)
        return plan

"""国内行程规划：并发采集、生成、验证与来源回填。"""

import asyncio
import inspect
import os
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from time import perf_counter

import httpx
from anthropic import APITimeoutError as AnthropicTimeout
from loguru import logger
from openai import APITimeoutError as OpenAITimeout

from ..models.schemas import SourceReference, TripPlan, TripRequest
from ..services.amap_service import get_amap_service
from ..services.llm_service import LLMResponse, get_llm
from .prompts import PLANNER_SYSTEM_PROMPT, build_planner_user_prompt, format_hotel_context, format_weather_context
from .response_parser import parse_trip_plan, repair_json_with_llm


@dataclass
class PlanningMetrics:
    total_ms: int = 0
    stage_ms: dict[str, int] = field(default_factory=dict)
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    llm_latency_ms: int = 0
    fallbacks: list[str] = field(default_factory=list)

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


def _attach_evidence(plan: TripPlan, request: TripRequest, evidence: dict) -> None:
    if not plan.cities:
        plan.cities = [stay.city for stay in request.cities]
    itinerary = [stay.city for stay in request.cities for _ in range(stay.days)]
    for index, day in enumerate(plan.days):
        if not day.city:
            day.city = itinerary[min(index, len(itinerary) - 1)]
        sources = evidence.get(day.city, {})
        for attraction in day.attractions:
            item = sources.get(attraction.name, {})
            attraction.sources = [SourceReference.model_validate(ref) for ref in item.get("sources", [])]
            attraction.name_zh = item.get("name_zh", "")
            attraction.ticket_price_source = "estimated"


class DomesticTripPlanner:
    def __init__(self, llm=None, amap_service=None):
        self.llm = llm if llm is not None else get_llm()
        self.amap_service = amap_service if amap_service is not None else get_amap_service()
        self.last_metrics: PlanningMetrics | None = None

    async def _collect_city(self, city: str, request: TripRequest, evidence: dict, metrics: PlanningMetrics):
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

        attractions, forecasts, hotels = await _gather_collectors(
            collect("attractions", asyncio.to_thread(search_xhs_attractions, city, keywords, language, evidence)),
            collect("weather", self.amap_service.aget_weather(city)),
            collect("hotels", self.amap_service.asearch_poi(hotel_query, city, limit=5)),
        )
        return (
            attractions or f"{city}暂无景点采集结果，请仅推荐有把握的真实景点。",
            format_weather_context(city, forecasts or []),
            format_hotel_context(city, hotels or []),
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
            # 同一城市重复停留时复用采集结果，行程中的停留顺序仍以请求为准。
            evidence = {stay.city: {} for stay in request.cities}
            await _progress(progress_callback, "attraction_search", "正在并行查询景点、天气和酒店...", 15)
            with metrics.stage("collect"):
                results = await _gather_collectors(*(
                    self._collect_city(city, request, items, metrics) for city, items in evidence.items()
                ))
            attractions, weather, hotels = {}, {}, {}
            for city, result in zip(evidence, results):
                attractions[city], weather[city], hotels[city] = result

            await _progress(progress_callback, "weather_search", "正在整理各城市天气预报...", 65)
            await _progress(progress_callback, "hotel_search", "正在汇总住宿建议与出行偏好...", 75)
            with metrics.stage("memory"):
                memory = await _memory(request, metrics)
            prompt = build_planner_user_prompt(request, attractions, weather, hotels, memory)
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
                        repair_json_with_llm(self.llm, raw, timeout=timeout, on_response=metrics.record), timeout
                    )
                    plan = parse_trip_plan(fixed, request)
                _attach_evidence(plan, request, evidence)
            return plan
        finally:
            metrics.total_ms = round((perf_counter() - started) * 1000)
            self.last_metrics = metrics
            summary = asdict(metrics)
            logger.bind(planning_metrics=summary).info("Domestic planning metrics {}", summary)

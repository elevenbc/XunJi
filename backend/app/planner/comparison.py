"""Compare verified plans. Persist only public trip data, never the planner or its clients."""
import asyncio
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter, time
from typing import Literal, TypedDict

from loguru import logger
from pydantic import BaseModel, ConfigDict

from ..models.schemas import PlanningReport, RouteComparison, RouteMetrics, TripPlan
from ..services.domestic_trip_service import recalculate_budget
from ..services.timeline import TIME_CONFLICTS, is_unknown
from .route_optimizer import compute_plan_distance_km


class RouteChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    route_id: Literal["primary", "alternative"]


@dataclass(frozen=True)
class Checkpoint:
    db: Path
    task_id: str

    @property
    def path(self):
        return str(self.db.with_suffix(".routes.db"))

    @property
    def config(self):
        return {"configurable": {"thread_id": self.task_id}}


@dataclass(frozen=True)
class PendingChoice:
    payload: dict


class Branches(TypedDict, total=False):
    primary: str
    alternative: str
    options: list[dict]
    selected: str
    checked_at: float
    compared_at: float
    comparison_ms: int
    comparison_tokens: int


def _key(stop):
    return stop.poi_id or stop.name


def _signature(plan):
    return [(d.city, d.overnight_zone, tuple(_key(s) for s in d.attractions)) for d in plan.days]


def _locked(plan):
    return {(i, j, _key(a)) for i, d in enumerate(plan.days) for j, a in enumerate(d.attractions) if a.locked}


def _conflicts(plan):
    return {(d.date, warning.code, _key(d.attractions[j]) if j is not None and 0 <= j < len(d.attractions) else "")
            for d in plan.days for warning in d.warnings if warning.code in TIME_CONFLICTS
            for j in [warning.attraction_index]}


def summarize(plan: TripPlan, route_id: str, brief: dict):
    days = plan.days
    stops = [a for day in days for a in day.attractions]
    warnings = [w.code for d in days for w in d.warnings]
    goals = list(dict.fromkeys(brief.get("priority_spots") or []))
    missing = [goal for goal in goals if not any(goal in (s.name + " " + s.name_zh) for s in stops)]
    times = [d.timeline.total_minutes for d in days if d.timeline and not d.schedule_stale
             and d.timeline.total_minutes is not None]
    report = plan.planning_report or PlanningReport()
    return dict(
        route_id=route_id, title="综合安排" if route_id == "primary" else "轻松优先",
        days=[dict(city=d.city, zone=d.zone, overnight=d.overnight_zone,
                   stops=[s.name for s in d.attractions], day_type=d.day_type) for d in days],
        missing=missing, conflicts=max(report.conflicts, sum(c in TIME_CONFLICTS for c in warnings)),
        unknown=max(report.unverified, sum(is_unknown(c) for c in warnings), len(days)-len(times)),
        peak_minutes=max(times) if len(times) == len(days) and times else None,
        distance_km=compute_plan_distance_km(plan), stops=len(stops),
        sourced=sum(bool(s.sources) for s in stops), budget=plan.budget.total if plan.budget else None,
    )


def _score(option):
    return (option["conflicts"], len(option["missing"]), option["unknown"],
            option["stops"] - option["sourced"], option["peak_minutes"] if option["peak_minutes"] is not None
            else float("inf"), option["distance_km"])


def _recommend(options):
    if len(options) > 1 and _score(options[0]) == _score(options[1]):
        return None
    return options[0]["route_id"]


def rank_plans(primary, alternative):
    brief = primary.planning_brief or {}
    options = [summarize(primary, "primary", brief)]
    if alternative is None or _signature(primary) == _signature(alternative):
        return options
    if (primary.start_date, primary.end_date, len(primary.days), _locked(primary)) != (
            alternative.start_date, alternative.end_date, len(alternative.days), _locked(alternative)):
        return options
    if primary.route_mode != "regional_loop" and [d.city for d in primary.days] != [d.city for d in alternative.days]:
        return options
    for original, other in zip(primary.days, alternative.days):
        if original.date != other.date or original.day_index != other.day_index:
            return options
    if not alternative.days or any(
        term and term in (s.name + " " + s.name_zh) for term in brief.get("exclusions", [])
        for d in alternative.days for s in d.attractions
    ):
        return options
    if (brief.get("origin_hub") and alternative.days[0].start_anchor != brief["origin_hub"]
            or brief.get("destination_hub") and alternative.days[-1].end_anchor != brief["destination_hub"]):
        return options
    second = summarize(alternative, "alternative", brief)
    if (not second["stops"] or second["conflicts"] > options[0]["conflicts"]
            or _conflicts(alternative) - _conflicts(primary)
            or (second["conflicts"] < options[0]["conflicts"] and second["unknown"] > options[0]["unknown"])
            or set(second["missing"]) - set(options[0]["missing"])
            or second["stops"] != second["sourced"]
            or any(d.schedule_stale or not d.timeline for d in alternative.days)):
        return options
    options.append(second)
    return sorted(options, key=_score)


def _compile(saver, build=None, deadline=None, notify=None):
    from langgraph.graph import END, START, StateGraph
    from langgraph.types import interrupt

    async def generate(state):
        plan = await build(None)
        return {"primary": plan.model_dump_json(), "checked_at": time()}

    async def diversify(state):
        base = TripPlan.model_validate_json(state["primary"])
        remaining = deadline - perf_counter() - 1
        if remaining < 10 or _locked(base) or any(d.schedule_stale or not d.timeline for d in base.days):
            return {}
        await notify("route_alternative", "正在复用攻略，核验另一条低负荷路线…", 91)
        started = perf_counter()
        try:
            async with asyncio.timeout(remaining):
                other = await build(base)
            return {"alternative": other.model_dump_json(),
                    "comparison_ms": round((perf_counter()-started)*1000)}
        except Exception as exc:
            logger.warning("Optional alternative unavailable: {}", type(exc).__name__)
            return {"comparison_ms": round((perf_counter()-started)*1000)}

    async def compare(state):
        await notify("route_compare", "正在比较时间冲突、重点覆盖和每日负荷…", 93)
        plans = [TripPlan.model_validate_json(state[key]) for key in ("primary", "alternative") if state.get(key)]
        options = rank_plans(plans[0], plans[1] if len(plans) > 1 else None)
        return {"options": options, "compared_at": time(), "comparison_tokens": sum(
            p.planning_report.tokens for p in plans if p.planning_report)}

    def choose(state):
        # LangGraph restarts this node on resume. No model, network or write before interrupt.
        route_id = interrupt({"options": state["options"]})
        if route_id not in {o["route_id"] for o in state["options"]}:
            raise ValueError("路线选项不存在")
        return {"selected": route_id}

    graph = StateGraph(Branches)
    for fn in (generate, diversify, compare, choose):
        graph.add_node(fn.__name__, fn)
    graph.add_edge(START, "generate")
    graph.add_edge("generate", "diversify")
    graph.add_edge("diversify", "compare")
    graph.add_conditional_edges("compare", lambda s: "choose" if len(s["options"]) > 1 else END)
    graph.add_edge("choose", END)
    return graph.compile(checkpointer=saver)


def _selected(state):
    key = state.get("selected", "primary")
    plan = TripPlan.model_validate_json(state[key])
    report = plan.planning_report or PlanningReport()
    other_key = "primary" if key == "alternative" else "alternative"
    if state.get(other_key):
        other = TripPlan.model_validate_json(state[other_key]).planning_report
        if other:
            for stage, ms in other.stage_ms.items():
                report.stage_ms[stage] = report.stage_ms.get(stage, 0) + ms
            report.llm_calls += other.llm_calls
            report.graph_hits += other.graph_hits
            report.gap_queries += other.gap_queries
            report.gap_hits += other.gap_hits
            if key == "alternative":
                report.elapsed_ms = other.elapsed_ms
    report.elapsed_ms += state.get("comparison_ms", 0)
    report.selected_route = next(o["title"] for o in state["options"] if o["route_id"] == key)
    report.comparison_tokens = state["comparison_tokens"]
    report.comparison_ms = state.get("comparison_ms", 0)
    options = state["options"]
    if len(options) > 1:
        report.comparison = RouteComparison(
            compared_at=state.get("compared_at", state["checked_at"]), selected=key,
            recommended=_recommend(options),
            options=[RouteMetrics.model_validate({**o, "unsourced": o["stops"] - o["sourced"]}) for o in options])
    plan.planning_report = report
    if len(state["options"]) == 1:
        plan.collection_notices.append("没有获得符合约束且路线不同的备选方案，已保留综合安排。")
    return plan


async def start_comparison(checkpoint, build, deadline, notify):
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
    async with AsyncSqliteSaver.from_conn_string(checkpoint.path) as saver:
        graph = _compile(saver, build, deadline, notify)
        state = await graph.ainvoke({"alternative": "", "selected": "primary"}, checkpoint.config,
                                    durability="sync")
        if state.get("__interrupt__"):
            return PendingChoice({"options": state["options"], "recommended": _recommend(state["options"])})
        return _selected(state)


async def resume_comparison(checkpoint, route_id, recheck):
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
    from langgraph.types import Command
    async with AsyncSqliteSaver.from_conn_string(checkpoint.path) as saver:
        graph = _compile(saver)
        snapshot = await graph.aget_state(checkpoint.config)
        state = snapshot.values
        if route_id not in {o["route_id"] for o in state.get("options", [])}:
            raise ValueError("没有对应的待确认路线，请重新打开任务。")
        if snapshot.next not in (("choose",), ()) or (not snapshot.next and state.get("selected") != route_id):
            raise ValueError("任务状态已变化，请重新打开任务。")
        refreshed = None
        if time() - state["checked_at"] > 900:
            refreshed = await asyncio.wait_for(recheck(TripPlan.model_validate_json(state[route_id])), 90)
            recalculate_budget(refreshed)
            refreshed.collection_notices.append("路线核验已超过 15 分钟，已重新查询营业时间与交通，请核对最新提醒。")
        if snapshot.next:
            state = await graph.ainvoke(Command(resume=route_id), checkpoint.config, durability="sync")
        if state.get("selected") != route_id:
            raise ValueError("任务状态已变化，请重新打开任务。")
        if refreshed:
            state = {**state, route_id: refreshed.model_dump_json()}
        return _selected(state)


async def clear_comparison(checkpoint):
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
    async with AsyncSqliteSaver.from_conn_string(checkpoint.path) as saver:
        await saver.adelete_thread(checkpoint.task_id)

"""Run with python -X utf8 -m evals.runner [--json] from backend/."""

import argparse
import asyncio
import json
from math import ceil
import os
import shutil
import socket
import tempfile
import uuid
from collections import Counter
from contextlib import contextmanager, redirect_stdout
from io import StringIO
from pathlib import Path
from statistics import mean
from time import perf_counter
from types import SimpleNamespace
from unittest.mock import patch

from loguru import logger

from app import config
from app.models.schemas import POIInfo, TripPlan
with redirect_stdout(StringIO()):
    # The optional signing module prints a startup banner on first import.
    from app.planner.pipeline import DomesticTripPlanner
    from app.services import xhs_service
from app.planner.candidates import CandidateRegistry
from app.planner.critic import check_plan_violations
from app.planner.intent import build_rule_brief
from app.planner.route_optimizer import compute_plan_distance_km
from app.planner.review import PlanningState
from app.planner.supervisor import Supervisor
from app.services.timeline import TIME_CONFLICTS
from app.services import domestic_trip_service as domestic
from app.services.day_replanner import replan_day
from app.services.llm_service import LLMResponse
from app.storage.knowledge_repository import KnowledgeRepository
from .scenarios import SCENARIOS, STAGED_SCENARIOS, EvalScenario, Stop
from .staged import evaluate_staged


@contextmanager
def _isolated():
    # Inherit the parent ACL on Windows (Python 3.13's mkdtemp uses mode 0700).
    root = Path(tempfile.gettempdir()) / f"tripstar-eval-{uuid.uuid4().hex}"
    root.mkdir()
    database = root / "knowledge.db"
    try:
        with (
            patch.dict(os.environ, APP_DB_PATH=str(database), ENABLE_USER_MEMORY="false", TRIP_PLANNER_TIMEOUT="30"),
            patch.object(config, "_RUNTIME_SETTINGS_FILE", root / "runtime_settings.json"),
            patch.object(socket.socket, "connect", side_effect=AssertionError("offline benchmark")) as connect,
            patch.object(socket.socket, "connect_ex", side_effect=AssertionError("offline benchmark")) as connect_ex,
            patch.object(socket, "getaddrinfo", side_effect=AssertionError("offline benchmark")) as dns,
        ):
            yield KnowledgeRepository(database)
            for operation in (connect, connect_ex, dns):
                operation.assert_not_called()
    finally:
        shutil.rmtree(root)


class FixtureMaps:
    """Only the provider boundary is simulated. Use real collection and time checks."""

    def __init__(self, case: EvalScenario):
        self.case = case
        self.stops = {s.name: s for day in case.days for s in day}
        if case.replacement:
            self.stops[case.replacement.name] = case.replacement
        self.ids = {name: f"fixture-{i}" for i, name in enumerate(self.stops)}
        self.searches = []

    def seed(self, repository):
        if self.case.no_cookie:
            return  # Cold start must go through the actual Amap fallback.
        for stay in self.case.request().cities:
            city = stay.city
            stops = [s for i, day in enumerate(self.case.days) if self.case.city_at(i) == city for s in day]
            if self.case.replacement:
                stops.append(self.case.replacement)
            pois = [{"city": city, "name": s.name, **s.location, "duration": s.minutes,
                     "sources": [{"kind": "note", "title": f"{city}实地笔记 · {s.name}",
                                  "url": self.source_url(s.name), "fetched_at": "2026-10-01"}]}
                    for s in stops]
            pairs = [(*self.case.pair, "")] if self.case.pair else []
            repository.save_ingestion(city, [], pois, pairs)

    def source_url(self, name):
        if self.case.no_cookie:
            return f"https://www.amap.com/detail/{self.ids[name]}"
        return f"fixture://{self.case.id}/{self.ids[name]}"

    async def aget_weather(self, city):
        return self.case.forecasts(city)

    async def asearch_poi(self, keywords, city, limit):
        if self.case.no_cookie and keywords.endswith(" 景点"):
            return self.search_poi(keywords, city)
        return []  # No hotel recommendation.

    def search_poi(self, keywords, city):
        self.searches.append((keywords, city))
        return [POIInfo(id=self.ids[s.name], name=s.name, type="景点", address=city, location=s.location)
                for s in self.stops.values()]

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def lookup(self, attraction, city):
        stop = self.stops[attraction.name]
        return {"id": self.ids[stop.name], "name": stop.name, "location": f"{stop.lon},{stop.lat}",
                "business": {"opentime_week": stop.hours}}

    async def travel(self, origin, destination, city, transportation):
        if self.case.long_leg:
            a, b = (self.stops[name] for name in self.case.long_leg)
            if {origin, destination} == {f"{a.lon},{a.lat}", f"{b.lon},{b.lat}"}:
                return 135
        return 20


class FixtureModel:
    def __init__(self, case):
        self.case = case
        self.prompt = ""

    async def ainvoke(self, messages, **options):
        self.prompt = messages[-1]["content"]
        return LLMResponse(self.case.raw_output())

    def invoke(self, messages, **options):
        # Deliberately put the locked stop first and corrupt its duration.
        day = json.loads(messages[-1]["content"])["current_day"]
        first, locked, _ = day["attractions"]
        locked["visit_duration"] = 1
        day["attractions"] = [locked, first, self.case.replacement.attraction(self.case.city)]
        return json.dumps(day, ensure_ascii=False)


def _grounded(plan: TripPlan, maps: FixtureMaps) -> bool:
    for day in plan.days:
        for stop in day.attractions:
            if stop.location.model_dump() != maps.stops[stop.name].location:
                return False
            if [s.url for s in stop.sources] != [maps.source_url(stop.name)]:
                return False
    return True


def _quality(case, plan, metrics):
    request = case.request()
    brief = build_rule_brief(request)
    hubs = [(brief.origin_hub, plan.days[0].start_anchor), (brief.destination_hub, plan.days[-1].end_anchor)]
    issues = Counter(v.code for v in check_plan_violations(
        plan, request, brief, None, CandidateRegistry(allow_shopping="购物" in brief.activities)))
    goals = set(brief.priority_spots + brief.activities)
    return dict(endpoints=sum(bool(hub) for hub, _ in hubs), matched=sum(hub == actual for hub, actual in hubs if hub),
                goals=len(goals), addressed=len(goals)-issues["UNADDRESSED_FOCUS"],
                stops=sum(len(d.attractions) for d in plan.days), junk=issues["JUNK_POI"],
                duplicates=issues["DUPLICATE_STOP"], critic=int(metrics.critic_triggered),
                fixed=int(metrics.critic_fixes > 0 and not metrics.violations_after))


async def _evaluate(case: EvalScenario, repository: KnowledgeRepository) -> dict:
    if case.itinerary:
        checks, plan, metrics = await evaluate_staged(case, repository)
        quality = _quality(case, plan, metrics)
        checks["endpoints"] = quality["matched"] == quality["endpoints"]
        checks["intent"] = quality["addressed"] == quality["goals"]
        checks["clean"] = quality["junk"] == quality["duplicates"] == 0
        before = metrics.route_distance_before_km
        return dict(passed=all(checks.values()), checks=checks, quality=quality, warnings=[],
                    graph_rag_hits=metrics.graph_rag_hits, before_km=before, after_km=metrics.route_distance_after_km,
                    reduction_pct=round(metrics.route_saved_km * 100 / before, 2) if before else 0.0)
    maps, model = FixtureMaps(case), FixtureModel(case)
    maps.seed(repository)
    planner = DomesticTripPlanner(model, maps, repository)
    with (
        patch.object(xhs_service, "get_settings", return_value=SimpleNamespace(xhs_cookie="")),
        patch.object(xhs_service, "get_amap_service", return_value=maps),
        patch.object(xhs_service, "_fetch_notes", side_effect=AssertionError("unexpected XHS call")) as fetch,
        patch("app.services.llm_service.get_llm", return_value=model),
        patch.object(domestic, "DomesticMapClient", return_value=maps),
        patch.object(domestic, "china_now", return_value="2026-10-01T09:00:00+08:00"),
    ):
        plan = await planner.plan_trip(case.request())
        metrics = planner.last_metrics
        before, after = metrics.route_distance_before_km, metrics.route_distance_after_km
        checks = {
            "json_valid": TripPlan.model_validate_json(plan.model_dump_json()) == plan,
            "itinerary": [len(d.attractions) for d in plan.days] == list(map(len, case.days))
            and Counter((d.city, a.name) for d in plan.days for a in d.attractions)
            == Counter((case.city_at(i), a.name) for i, day in enumerate(case.days) for a in day),
            "evidence_grounded": _grounded(plan, maps),
            "route": "route_optimize" in metrics.stage_ms and compute_plan_distance_km(plan) == after
            and (before > after if case.expect_saving else before >= after),
        }
        if case.pair:
            pair = " ↔ ".join(sorted(case.pair))
            checks["graph_pair"] = (f"{pair}（直线" in model.prompt and
                "共现×" in model.prompt.partition(f"{pair}（直线")[2].partition("）")[0] and
                any(set(case.pair) <= {a.name for a in d.attractions} for d in plan.days))
        if case.rainy_indoor:
            ranking = model.prompt.partition(f"{case.city}候选景点：")[2].split("\n")[0]
            checks["graphrag_weather_hit"] = (
                "白天中雨" in model.prompt and "天气适配建议" in model.prompt
                and case.rainy_indoor in "、".join(ranking.split("、")[:2])
            )
        if case.no_cookie:
            checks["amap_fallback"] = (not fetch.called and maps.searches == [(case.preference + " 景点", case.city)]
                                       and all(a.sources[0].kind == "amap" for d in plan.days for a in d.attractions))
        if case.forged:
            checks["forgery_removed"] = "forged.invalid" not in plan.model_dump_json()
        if case.malformed:
            checks["local_repair"] = (plan.budget.total_transportation == 84 and
                                      plan.overall_suggestions == '试试"一盅两件"早茶' and "json_repair" not in metrics.fallbacks)
        if case.expect_cluster:
            checks["cluster"] = {a.name for a in plan.days[0].attractions} in (
                {"断桥残雪", "白堤"}, {"西溪湿地周家村", "西溪湿地深潭口"})
        plan = await domestic.check_plan(plan)
        domestic.recalculate_budget(plan)
        warnings = [(w.code, d.attractions[w.attraction_index].name)
                    for d in plan.days for w in d.warnings if w.attraction_index is not None]
        if case.expected_warning:
            checks["conflict_detected"] = case.expected_warning in warnings
        if case.transfer:
            index, city = case.transfer
            day = plan.days[index]
            checks["transfer"] = (
                day.is_transfer_day and day.city == city and "高铁" in day.transfer_info
                and {a.name for a in day.attractions} == {s.name for s in case.days[index]}
                and plan.budget.total_inter_city_transport == 515 and plan.budget.total == 599
            )
        if case.replacement:
            revised = await replan_day(plan, 0, "保留橘子洲，增加坡子街")
            stops = revised.days[0].attractions
            checks["locked_replan"] = (
                stops[1].locked and stops[1].name == case.days[0][1].name
                and stops[1].visit_duration == case.days[0][1].minutes
                and stops[2].name == case.replacement.name and revised.days[1:] == plan.days[1:]
            )
        # Retain detection on the frozen baseline, then exercise the same reviewer as generation.
        state = PlanningState(plan, perf_counter() + 15)
        checked = await Supervisor().run(state, maps)
        def conflicts(value):
            return Counter((d.date, w.code, d.attractions[w.attraction_index].name
                           if w.attraction_index is not None else "")
                           for d in value.days for w in d.warnings if w.code in TIME_CONFLICTS)
        def locked(value):
            return [(d.date, j, a.name) for d in value.days for j, a in enumerate(d.attractions) if a.locked]
        before_errors, after_errors = conflicts(plan), conflicts(checked)
        checks["final_check"] = (state.stop_reason not in {"deadline", "unavailable"}
                                 and not (after_errors - before_errors) and locked(plan) == locked(checked)
                                 and all(d.timeline and not d.schedule_stale for d in checked.days))
        if case.expected_warning and case.expected_warning[0] == "closed_day":
            checks["closure_repaired"] = not any(code == "closed_day" for _, code, _ in after_errors)
        if case.expected_warning and case.expected_warning[0] == "insufficient_visit_time":
            preview = await Supervisor().run(PlanningState(checked, perf_counter()+15), maps, preview_day=0)
            checks["time_preview"] = (checked.days[0].start_time == "09:00" and
                                      preview.days[0].start_time == "08:30" and not conflicts(preview))
        return {"passed": all(checks.values()), "checks": checks, "warnings": warnings,
                "review": {"before": before_errors.total(), "after": after_errors.total(),
                           "attempts": state.attempts, "accepted": state.version},
                "quality": _quality(case, plan, metrics),
                "graph_rag_hits": metrics.graph_rag_hits, "before_km": before, "after_km": after,
                "reduction_pct": round(metrics.route_saved_km * 100 / before, 2) if before else 0.0}


async def _run(cases):
    results = []
    for case in cases:
        started = perf_counter()
        row = {"id": case.id, "title": case.title}
        try:
            with _isolated() as repository:
                row.update(await _evaluate(case, repository))
        except Exception as error:
            row.update(passed=False, checks={}, error=f"{type(error).__name__}: {error}")
        row["elapsed_ms"] = round((perf_counter() - started) * 1000, 2)
        results.append(row)
    return results


def run_benchmark(*, include_staged=False) -> dict:
    """Preserve the historical twelve-case API. The CLI runs both suites."""
    cases = SCENARIOS + STAGED_SCENARIOS if include_staged else SCENARIOS
    rows = asyncio.run(_run(cases))
    totals = Counter()
    for row in rows:
        totals.update(row.get("quality", {}))

    def ratio(hits, eligible):
        return totals[hits] / totals[eligible] if totals[eligible] else 0.0

    def rate(key, eligible=lambda case: True):
        hits = [bool(row["checks"].get(key)) for case, row in zip(cases, rows) if eligible(case)]
        return sum(hits) / len(hits) if hits else 0.0

    def average(key):
        values = [row[key] for row in rows if key in row]
        return round(mean(values), 3) if values else 0.0

    times = sorted(row["elapsed_ms"] for row in rows)
    return {"summary": {
        "p50_scenario_ms": times[ceil(len(times)*.50)-1], "p95_scenario_ms": times[ceil(len(times)*.95)-1],
        "total_scenarios": len(rows), "passed_scenarios": sum(row["passed"] for row in rows),
        "json_valid_rate": rate("json_valid"), "evidence_grounded_rate": rate("evidence_grounded"),
        "endpoint_satisfaction_rate": ratio("matched", "endpoints"), "focus_coverage_rate": ratio("addressed", "goals"),
        "junk_poi_rate": ratio("junk", "stops"), "duplicate_stop_rate": ratio("duplicates", "stops"),
        "critic_success_rate": ratio("fixed", "critic"), "quality_counts": dict(totals),
        "conflict_detection_rate": rate("conflict_detected", lambda c: c.expected_warning),
        "graphrag_weather_hit_rate": rate("graphrag_weather_hit", lambda c: c.rainy_indoor),
        "avg_distance_before_km": average("before_km"), "avg_distance_after_km": average("after_km"),
        "avg_distance_reduction_pct": average("reduction_pct"), "avg_scenario_ms": average("elapsed_ms"),
    }, "scenarios": rows}


def format_markdown_report(report: dict) -> str:
    s = report["summary"]
    lines = [
        f"## 国内行程离线评测（{s['passed_scenarios']}/{s['total_scenarios']} 通过）", "",
        "| 解析后 JSON 有效 | 来源可追溯 | 预期告警检出 | 雨天室内召回 | 平均耗时 |",
        "| ---: | ---: | ---: | ---: | ---: |",
        f"| {s['json_valid_rate']:.1%} | {s['evidence_grounded_rate']:.1%} | {s['conflict_detection_rate']:.1%} "
        f"| {s['graphrag_weather_hit_rate']:.1%} | {s['avg_scenario_ms']:.1f} ms |", "",
        f"场景耗时 P50 {s['p50_scenario_ms']} ms，P95 {s['p95_scenario_ms']} ms。", "",
        "| 起终点满足 | 重点落实或解释 | 垃圾景点 | 无理由重复 | Critic 修复成功 |",
        "| ---: | ---: | ---: | ---: | ---: |",
        f"| {s['endpoint_satisfaction_rate']:.1%} | {s['focus_coverage_rate']:.1%} | {s['junk_poi_rate']:.1%} "
        f"| {s['duplicate_stop_rate']:.1%} | {s['critic_success_rate']:.1%} |", "",
        "| 场景 | 结果 | 优化前 km | 优化后 km | 降幅 |", "| --- | --- | ---: | ---: | ---: |",
    ]
    for row in report["scenarios"]:
        if "error" in row:
            lines.append(f"| {row['title']} | {row['error']} | — | — | — |")
            continue
        status = "通过" if row["passed"] else "失败 " + ", ".join(k for k, v in row["checks"].items() if not v)
        lines.append(f"| {row['title']} | {status} | {row['before_km']:.2f} | {row['after_km']:.2f} "
                     f"| {row['reduction_pct']:.1f}% |")
    lines.extend([f"| **场景均值** | | **{s['avg_distance_before_km']:.2f}** | **{s['avg_distance_after_km']:.2f}** "
                  f"| **{s['avg_distance_reduction_pct']:.1f}%** |", "",
                  "距离按每日景点及已知住宿点间直线距离累计。降幅按场景等权平均。告警和天气仅统计含对应目标的场景。"])
    return "\n".join(lines)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON")
    args = parser.parse_args()
    logger.remove()
    report = run_benchmark(include_staged=True)
    print(json.dumps(report, ensure_ascii=False, indent=2) if args.json else format_markdown_report(report))
    raise SystemExit(int(report["summary"]["passed_scenarios"] != report["summary"]["total_scenarios"]))

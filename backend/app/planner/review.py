"""Request-local specialist contracts. Only the supervisor publishes a checked snapshot."""
import json
from collections import Counter
from dataclasses import dataclass, field
from time import perf_counter

from loguru import logger

from ..models.schemas import TripPlan, TripRequest, TripWarning
from ..services.domestic_trip_service import check_days, recalculate_budget
from ..services.decisions import ensure_visits, record_structure
from ..services.geo import haversine_meters
from ..services.timeline import TIME_CONFLICTS, clock, is_unknown, minutes, windows_for
from .candidates import CandidateRegistry
from .assembler import add_tradeoffs, assemble_trip_plan
from .critic import apply_patches, check_plan_violations, critic_messages, quick_repair
from .grounded import grounded_recall
from .prompts import draft_messages
from .response_parser import parse_json_object
from .intent import PlanningBrief
from .skeleton import RouteSkeleton, build_route_skeleton


@dataclass(frozen=True)
class Issue:
    code: str
    day: int
    slot: int | None
    subject: str
    status: str
    message: str

    @property
    def key(self):
        return self.day, self.code, self.subject


@dataclass(frozen=True)
class Proposal:
    version: int
    reason: str
    source: tuple[int, int]
    target: tuple[int, int]
    wait: int = 0
    first_arrival: str = ""

    @property
    def days(self):
        return {self.source[0], self.target[0]}


@dataclass
class PlanningState:
    plan: TripPlan
    deadline: float
    request: TripRequest | None = None
    brief: PlanningBrief | None = None
    skeleton: RouteSkeleton | None = None
    registry: CandidateRegistry | None = None
    version: int = 0
    issues: list[Issue] = field(default_factory=list)
    attempts: int = 0
    cross_attempts: int = 0
    refreshed: bool = False
    stop_reason: str = ""
    changes: list[str] = field(default_factory=list)

    @property
    def remaining(self):
        return self.deadline - perf_counter()


def identity(stop):
    return stop.poi_id or stop.name


def inspect_plan(state: PlanningState, plan: TripPlan) -> list[Issue]:
    issues = []
    for i, day in enumerate(plan.days):
        for warning in day.warnings:
            if warning.code in TIME_CONFLICTS:
                status = "FAIL_HARD"
            elif is_unknown(warning.code):
                status = "WARN_UNVERIFIED"
            else:
                continue
            j = warning.attraction_index
            name = identity(day.attractions[j]) if j is not None and 0 <= j < len(day.attractions) else ""
            issues.append(Issue(warning.code, i, j, name, status, warning.message))
    if state.request and state.brief and state.registry is not None:
        for v in check_plan_violations(plan, state.request, state.brief, state.skeleton, state.registry):
            if v.severity == "error":
                issues.append(Issue(v.code, next(iter(v.day_indices), -1), None, v.message, "FAIL_HARD", v.message))
    return issues


class Research:
    """Gather grounded candidates and selectively replenish missing evidence."""
    @staticmethod
    def gaps(brief, registry, city):
        known = [c for c in registry.by_id.values() if c.role == "attraction" and c.location
                 and c.sources and city in (c.region, c.cityname)]
        return [term for term in dict.fromkeys([*brief.priority_spots, *brief.requested_spots, *brief.activities])
                if not any(term in c.name or term in c.aliases for c in known)]

    async def recall(self, request, brief, route, registry, maps, weather, graph, metrics, graphs, report):
        await grounded_recall(route, brief, registry, maps, weather)
        await report("weather_search", "正在匹配途经城市的实际预报和攻略…", 67)
        places = [*route.cities, *(d.zone for d in route.days if d.sub_attraction_queries)]
        await graphs(places, request, weather, registry, graph, metrics, brief=brief)

    async def refresh(self, state, maps, indices):
        days = {v.day for v in state.issues if v.day in indices
                and v.code in ("hours_unknown", "travel_unknown", "endpoint_unknown")}
        if not days or state.refreshed:
            return
        state.refreshed = True
        if hasattr(maps, "retry_missing"):
            maps.retry_missing([state.plan.days[i] for i in days])
        trial = await check_days(state.plan, days, maps, verify_geo=False)
        # New evidence can expose a real conflict. Retain it for the repair step.
        state.plan = trial
        state.issues = inspect_plan(state, trial)


class Schedule:
    """Draft days under the route constraints, then propose local edits."""
    async def draft(self, request, brief, route, registry, weather, graph, memory, deadline, metrics, generate, repair,
                    previous=None):
        with metrics.stage("draft"):
            messages = draft_messages(request, brief, route, registry, weather, graph, memory, previous)
            raw = await generate(messages, deadline, metrics)
        with metrics.stage("parse"):
            def assemble(text):
                return assemble_trip_plan(parse_json_object(text), request, brief, route, registry, weather)

            try:
                return assemble(raw)
            except ValueError:
                return assemble(await repair(raw))

    def propose(self, state, issue, *, preview=False):
        i, j = issue.day, issue.slot
        day = state.plan.days[i]
        if j is None or issue.code not in {"outside_hours", "insufficient_visit_time"}:
            return None
        stop = day.attractions[j]
        if not stop.estimated_arrival or len(stop.estimated_arrival) != 5:
            return None
        windows = windows_for(day, j) or []
        arrival = minutes(stop.estimated_arrival)
        if preview and not j:
            # Changing the requested first arrival is a human decision.
            options = [max(a, min(arrival, b - stop.visit_duration)) for a, b in windows
                       if b - a >= stop.visit_duration]
            if options:
                best = min(options, key=lambda t: abs(t-arrival))
                if 0 < abs(best - arrival) <= 120 and best < 1440:
                    return Proposal(state.version, issue.code, (i, j), (i, j), first_arrival=clock(best))
        # Prefer a short, explicit wait over moving a visit. Preserve first arrival.
        for start, end in windows:
            wait = start - arrival
            if j and 0 < wait <= 60 and start + stop.visit_duration <= end and j not in day.wait_before:
                return Proposal(state.version, issue.code, (i, j), (i, j), wait)
        if stop.locked:
            return None
        for k in sorted(range(len(day.attractions)), key=lambda x: abs(x-j)):
            other = day.attractions[k]
            if k == j or other.locked or not other.estimated_arrival or len(other.estimated_arrival) != 5:
                continue
            at = minutes(other.estimated_arrival)
            if any(a <= at and at + stop.visit_duration <= b for a, b in windows):
                return Proposal(state.version, issue.code, (i, j), (i, k))
        return None


class Route:
    """Plan cross-day anchors and limit exchanges to comparable days."""

    async def compare_overnight(self, state, maps, i):
        """A conservative two-day what-if for self-drive trips. Never move a booking."""
        days = state.plan.days
        if not state.registry or i + 1 >= len(days):
            return None
        day, following = days[i:i+2]
        if (not day.hotel or not following.attractions or not day.timeline or not following.timeline
                or not all("自驾" in d.transportation or "驾车" in d.transportation for d in (day, following))):
            return None
        if (day.end_anchor and day.end_anchor not in (day.overnight_zone, day.hotel.name)
                or following.start_anchor and following.start_anchor not in (day.overnight_zone, day.hotel.name)):
            return None
        origin = day.attractions[-1] if day.attractions else days[i-1].hotel if i else None
        if not origin or not origin.location or not origin.poi_id or not following.attractions[0].poi_id:
            return None
        finish = following.attractions[0].location
        old = day.timeline.outbound_minutes if day.attractions else day.timeline.inbound_minutes
        next_leg = following.timeline.inbound_minutes
        totals = day.timeline.travel_minutes, following.timeline.travel_minutes
        if None in (old, next_leg, *totals) or not old:
            return None

        def point(loc):
            return loc.longitude, loc.latitude

        def distance(hotel):
            return max(haversine_meters(point(origin.location), point(hotel.location)),
                       haversine_meters(point(hotel.location), point(finish)))

        alternatives = [c for c in state.registry.by_id.values() if c.role == "hotel" and c.location
                        and c.poi_id and c.sources and c.poi_id != day.hotel.poi_id and c.zones]
        if not alternatives:
            return None
        option = min(alternatives, key=distance)
        if day.hotel.location and distance(option) >= distance(day.hotel):
            return None

        def coordinate(loc):
            return f"{loc.longitude},{loc.latitude}"

        first = await maps.travel(coordinate(origin.location), coordinate(option.location), day.city, "自驾")
        second = await maps.travel(coordinate(option.location), coordinate(finish), following.city, "自驾")
        if first is None or second is None:
            return None
        projected = totals[0] - old + first, totals[1] - next_leg + second
        if projected[0] >= totals[0] or max(projected) >= max(totals):
            return None
        return TripWarning(code="overnight_review", message=(
            f"可比较在{option.zones[0]}过夜（参考{option.name}）。两天驾驶估时从 {totals[0]}/{totals[1]} 分钟"
            f"变为 {projected[0]}/{projected[1]} 分钟。仅比较车程，住宿与次日时间需另核实，未更改行程。"))

    async def skeleton(self, request, brief, prompt, registry, maps, generate, repair, metrics):
        result = await build_route_skeleton(request, brief, prompt, registry, maps, generate, repair)
        if isinstance(result, RouteSkeleton):
            metrics.skeleton_days = len(result.days)
            metrics.verified_legs = sum(d.verified_distance_km is not None for d in result.days)
        return result

    @staticmethod
    def neighbors(plan, i):
        day = plan.days[i]
        if day.is_transfer_day or day.day_type != "sightseeing" or plan.route_mode == "regional_loop":
            return []
        return sorted((k for k, d in enumerate(plan.days) if k != i and d.city == day.city
                       and d.zone == day.zone and not d.is_transfer_day and d.day_type == "sightseeing"
                       and not any(w.code == "location_outlier" for w in d.warnings)
                       and any(not a.locked for a in d.attractions)), key=lambda n: abs(n-i))

    def propose(self, state, issue, *, preview=False):
        i, j = issue.day, issue.slot
        day = state.plan.days[i]
        if j is None or day.is_transfer_day or day.day_type != "sightseeing":
            return None
        stop = day.attractions[j]
        if (stop.locked and not preview) or state.plan.route_mode == "regional_loop":
            return None
        neighbors = self.neighbors(state.plan, i)
        for k in (neighbors[:1] if preview else neighbors):
            other = state.plan.days[k]
            if not preview and day.overnight_zone and other.overnight_zone and day.overnight_zone != other.overnight_zone:
                continue
            for n, candidate in enumerate(other.attractions):
                if candidate.locked or not candidate.estimated_arrival or len(candidate.estimated_arrival) != 5:
                    continue
                test = other.model_copy(update={"attractions": [stop]})
                at = minutes(candidate.estimated_arrival)
                if any(a <= at and at + stop.visit_duration <= b for a, b in windows_for(test, 0) or []):
                    return Proposal(state.version, issue.code, (i, j), (k, n))
        return None


class Critic:
    async def repair_structure(self, plan, request, brief, route, registry, metrics, deadline, generate):
        def check():
            return check_plan_violations(plan, request, brief, route, registry)

        initial = check()
        metrics.violations_before = len(initial)
        ensure_visits(plan, initial=True)
        original = plan.model_copy(deep=True) if initial else None
        quick_repair(plan, brief, registry)
        issues = check()
        metrics.quick_fixes = max(0, metrics.violations_before - len(issues))
        if deadline - perf_counter() >= 15 and any(v.repairable and v.severity == "error" for v in issues):
            metrics.critic_triggered = True
            try:
                raw = await generate(critic_messages(plan, issues, registry),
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
        if original:
            record_structure(original, plan, initial, remaining)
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

    async def check(self, plan, maps, indices, *, verify_geo=False):
        trial = await check_days(plan, indices, maps, verify_geo=verify_geo)
        recalculate_budget(trial)
        return trial

    @staticmethod
    def improves(state, trial, issues):
        def keys(items, status):
            return Counter(v.key for v in items if v.status == status)

        before, after = (keys(group, "FAIL_HARD") for group in (state.issues, issues))
        unknown, new_unknown = (keys(group, "WARN_UNVERIFIED") for group in (state.issues, issues))
        if after - before or new_unknown - unknown:
            return False

        def load(plan):
            return sum(d.timeline.total_minutes or 0 for d in plan.days if d.timeline)
        return (after.total(), new_unknown.total(), load(trial)) < (
            before.total(), unknown.total(), load(state.plan))

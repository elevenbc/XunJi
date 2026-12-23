"""Bounded review of the final itinerary. No model calls or persistence here."""
import asyncio

from loguru import logger

from ..models.schemas import DayTimeline, TripWarning
from ..services.decisions import ensure_visits, record_repair
from ..services.timeline import TIME_CONFLICTS, minutes
from .review import (Critic, PlanningState, Proposal, Research, Route, Schedule, can_delay,
                     description_start, identity, inspect_plan, time_locked)


def fingerprint(plan):
    return tuple((d.date, d.start_time, tuple(sorted(d.wait_before.items())),
                  tuple(identity(a) for a in d.attractions)) for d in plan.days)


def _patch(plan, proposal: Proposal, preview):
    """No free-form writes from the caller. Only existing stops or explicit pauses."""
    i, j = proposal.source
    k, n = proposal.target
    for d, slot in (proposal.source, proposal.target):
        if not 0 <= d < len(plan.days) or not 0 <= slot < len(plan.days[d].attractions):
            return None
    trial = plan.model_copy(deep=True)
    left, right = trial.days[i], trial.days[k]
    a, b = left.attractions[j], right.attractions[n]
    if proposal.first_arrival:
        if i != k or n != 0:
            return None
        if proposal.reason == "description_time_unknown":
            if proposal.first_arrival != description_start(left, j):
                return None
        elif j or (not preview and (not can_delay(left) or proposal.reason != "outside_hours"
                                    or not 0 < minutes(proposal.first_arrival) - minutes(left.start_time) <= 90)):
            return None
        old = left.start_time
        left.start_time = proposal.first_arrival
        return trial, f"第{i+1}天抵达「{b.name}」的时间从 {old} 调整到 {left.start_time}"
    if proposal.reason == "description_time_unknown":
        return None
    if proposal.wait:
        if (i, j) != (k, n) or not 0 < proposal.wait <= 60 or j in left.wait_before:
            return None
        left.wait_before[j] = proposal.wait
        return trial, f"第{i+1}天游览{a.name}前预留 {proposal.wait} 分钟"
    if time_locked(b) or (time_locked(a) and not preview):
        return None
    if i != k and k not in Route.neighbors(plan, i):
        return None
    if (left.city, left.zone) != (right.city, right.zone):
        return None
    left.attractions[j], right.attractions[n] = b, a
    left.wait_before.pop(j, None)
    right.wait_before.pop(n, None)
    return trial, f"第{i+1}天第{j+1}站「{a.name}」与第{k+1}天第{n+1}站「{b.name}」互换"


class Supervisor:
    def __init__(self):
        self.research = Research()
        self.route = Route()
        self.schedule = Schedule()
        self.critic = Critic()

    async def commit(self, state, proposal, maps, *, preview=False):
        if proposal.version != state.version or not any(
                v.code == proposal.reason and (v.day, v.slot) == proposal.source for v in state.issues):
            return False
        candidate = _patch(state.plan, proposal, preview)
        if not candidate:
            return False
        trial, summary = candidate
        original = state.plan
        snapshot = original.model_dump_json()
        # Anchors and hotels do not change for swaps, so only these days' legs change.
        checked = await self.critic.check(trial, maps, proposal.days)
        if (proposal.version != state.version or original is not state.plan
                or snapshot != state.plan.model_dump_json()):
            return False
        for i in proposal.days:
            expected = trial.days[i]
            actual = checked.days[i]
            if [(s.name, s.poi_id, s.locked) for s in expected.attractions] != [
                    (s.name, s.poi_id, s.locked) for s in actual.attractions]:
                return False
        issues = inspect_plan(state, checked)
        if proposal.reason == "description_time_unknown":
            i, j = proposal.source
            if any(w.code in {"busy_day", "day_limit", "previous_day_departure"}
                   or (w.code == proposal.reason and w.attraction_index == j)
                   for w in checked.days[i].warnings):
                return False
        if not self.critic.improves(state, checked, issues):
            return False
        ensure_visits(checked)
        record_repair(state, proposal, checked, issues, summary)
        state.plan, state.issues = checked, issues
        state.version += 1
        state.changes.append(summary)
        return True

    async def _run(self, state, maps, preview_day, verify_geo):
        indices = (list(range(len(state.plan.days))) if preview_day is None
                   else [preview_day, *self.route.neighbors(state.plan, preview_day)[:1]])
        state.plan = await self.critic.check(state.plan, maps, indices, verify_geo=verify_geo)
        state.issues = inspect_plan(state, state.plan)
        if state.remaining > 1:
            await self.research.refresh(state, maps, indices)
        seen = {fingerprint(state.plan)}
        tried = set()
        while state.attempts < 2 and state.remaining > 0.25:
            proposal = None
            # Give hard conflicts first use of the shared two-attempt budget.
            for issue in sorted(state.issues, key=lambda issue: issue.code not in TIME_CONFLICTS):
                description = issue.code == "description_time_unknown"
                if (issue.code not in TIME_CONFLICTS and not description
                        or preview_day is not None and issue.day != preview_day):
                    continue
                if any(w.code == "location_outlier" for w in state.plan.days[issue.day].warnings):
                    continue
                proposal = self.schedule.propose(state, issue, preview=preview_day is not None, tried=tried)
                if not description and (proposal is None or proposal in tried) and not state.cross_attempts:
                    proposal = self.route.propose(state, issue, preview=preview_day is not None)
                if proposal and proposal not in tried:
                    break
                proposal = None
            if not proposal:
                state.stop_reason = "no_safe_action" if state.issues else "verified"
                return
            tried.add(proposal)
            state.attempts += 1
            state.cross_attempts += int(len(proposal.days) > 1)
            if await self.commit(state, proposal, maps, preview=preview_day is not None):
                key = fingerprint(state.plan)
                if key in seen:
                    state.stop_reason = "repeated"
                    return
                seen.add(key)
        state.stop_reason = "attempt_limit" if state.attempts >= 2 else "deadline"
        if not state.issues:
            state.stop_reason = "verified"

    async def run(self, state: PlanningState, maps, *, preview_day=None, verify_geo=False):
        try:
            async with asyncio.timeout(max(0, state.remaining - 0.15)):
                await self._run(state, maps, preview_day, verify_geo)
                if state.remaining > 2 and not state.cross_attempts and state.attempts < 2 and state.registry:
                    for issue in state.issues:
                        if issue.code == "driving_limit":
                            state.cross_attempts += 1
                            state.attempts += 1
                            note = await self.route.compare_overnight(state, maps, issue.day)
                            if note:
                                state.plan.days[issue.day].warnings.append(note)
                            break
        except (TimeoutError, OSError) as exc:
            state.stop_reason = "deadline" if isinstance(exc, TimeoutError) else "unavailable"
            logger.warning("Feasibility review interrupted: {}", type(exc).__name__)
            for day in state.plan.days:
                if not day.timeline or day.schedule_stale:
                    day.timeline = DayTimeline()
                    day.schedule_stale = True
                    day.warnings.append(TripWarning(code="verification_incomplete", message="时间与交通核验未完成，请重查当天安排。"))
            state.plan.collection_notices.append("可行性核验或修复未完成，已保留最近一次方案。")
            state.issues = inspect_plan(state, state.plan)
        for issue in state.issues:
            if preview_day is not None and issue.day != preview_day:
                continue
            if issue.code in {"day_limit", "driving_limit", "previous_day_departure"}:
                day = state.plan.days[issue.day]
                if any(w.code == "overnight_review" for w in day.warnings):
                    continue
                day.warnings.append(TripWarning(code="overnight_review",
                    message="建议核对首尾接驳，考虑在途中增加一晚或调整过夜地。已保留原住宿。"))
            elif issue.code == "closed_day" and issue.slot is not None:
                stop = state.plan.days[issue.day].attractions[issue.slot]
                if stop.locked and preview_day is None:
                    state.plan.days[issue.day].warnings.append(TripWarning(code="locked_review",
                        message=f"{stop.name}已锁定，保留原位置。可查看换日建议后决定是否调整。"))
        return state.plan

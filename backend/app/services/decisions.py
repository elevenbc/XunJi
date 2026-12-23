"""Visit identities and factual, revision-scoped planning evidence."""
from uuid import uuid4

from ..models.schemas import DecisionRecord, OpeningHoursInfo, TripPlan


def ensure_visits(plan: TripPlan, *, initial=False, preserve_legacy=False):
    """A POI may be visited twice. Never renumber visits on an edit."""
    seen = set()
    for day in plan.days:
        for stop in day.attractions:
            if preserve_legacy and not stop.visit_id:
                continue
            if not stop.visit_id or stop.visit_id in seen:
                stop.visit_id = f"v{len(seen) + 1}" if initial else uuid4().hex
                if stop.visit_id in seen:
                    stop.visit_id = uuid4().hex
            seen.add(stop.visit_id)


def reconcile_visits(plan: TripPlan, saved: TripPlan, *, preview=False):
    """Do not let a replacement inherit an earlier visit's provenance."""
    old = {s.visit_id: (d, i, s) for d in saved.days for i, s in enumerate(d.attractions) if s.visit_id}
    for day in plan.days:
        for stop in day.attractions:
            if stop.visit_id not in old:
                continue
            original_day, index, previous = old[stop.visit_id]
            outlier = any(w.code == "location_outlier" and w.attraction_index == index
                          for w in original_day.warnings)
            correction = outlier and (stop.name == previous.name or
                                      (stop.poi_id and stop.name == original_day.zone + previous.name))
            same_place = stop.name == previous.name and (
                (stop.poi_id and stop.poi_id == previous.poi_id)
                or (stop.location == previous.location and
                    not (stop.poi_id and previous.poi_id and stop.poi_id != previous.poi_id)))
            if correction or same_place:
                continue
            stop.visit_id = uuid4().hex
            stop.candidate_id = ""
            stop.retrieval_channels = []
            stop.visit_window = None
            stop.follows = []
            stop.leg_mode = ""
            stop.sources = [s for s in stop.sources if s not in previous.sources]
            stop.reservation_required = False
            stop.reservation_tips = ""
            stop.name_zh = stop.name
            stop.opening_hours = OpeningHoursInfo()
            stop.image_url = None
            stop.rating = None
            if stop.poi_id == previous.poi_id:
                stop.poi_id = ""
    ensure_visits(plan, preserve_legacy=not (preview or old))


def _day_text(day):
    stops = " → ".join(
        f"{stop.name}（{stop.estimated_arrival}）" if stop.estimated_arrival else stop.name
        for stop in day.attractions)
    return f"{day.date} · {stops or '转场'}"


def _basis(plan, i):
    day = plan.days[i]
    def stay(d):
        hotel = d.hotel if d else None
        if not hotel:
            return None
        point = hotel.location
        return [hotel.name, point.longitude if point else None, point.latitude if point else None]

    return [day.date, day.start_time, day.start_anchor or "", day.end_anchor or "", day.transportation,
            stay(plan.days[i-1] if i else None), stay(day),
            [[a.visit_id, a.name, a.location.longitude, a.location.latitude, a.visit_duration,
              day.wait_before.get(j, 0)] for j, a in enumerate(day.attractions)],
            [m.type for m in day.meals]]


def record_repair(state, proposal, checked, issues, summary):
    """Only called after the supervisor has accepted the verified transaction."""
    before = state.plan
    days = sorted(proposal.days)
    positions = sorted({proposal.source, proposal.target})
    visits = [checked.days[i].attractions[j].visit_id for i, j in positions]
    evidence = [v.message for v in state.issues if v.code == proposal.reason
                and (v.day, v.slot) == proposal.source]
    checked.decisions.append(DecisionRecord(
        id=uuid4().hex, kind="repair", day_indices=days, visit_ids=visits,
        codes=[proposal.reason], evidence=evidence, summary=summary,
        before=[_day_text(before.days[i]) for i in days],
        after=[_day_text(checked.days[i]) for i in days],
        basis=[_basis(checked, i) for i in days],
        checked_at=checked.days[proposal.source[0]].schedule_checked_at,
        before_count=sum(v.status == "FAIL_HARD" for v in state.issues),
        after_count=sum(v.status == "FAIL_HARD" for v in issues)))


def record_structure(before, after, initial, remaining):
    """Record the observed change in the entire structural check, without inferring motives."""
    days = [i for i, (old, new) in enumerate(zip(before.days, after.days))
            if old.attractions != new.attractions]
    if not days or not initial:
        return
    old_ids = {s.visit_id for day in before.days for s in day.attractions}
    ensure_visits(after)
    visits = [s.visit_id for i in days for s in after.days[i].attractions if s.visit_id not in old_ids]
    after.decisions.append(DecisionRecord(
        id=uuid4().hex, kind="structure", day_indices=days, visit_ids=visits,
        codes=list(dict.fromkeys(v.code for v in initial)),
        evidence=list(dict.fromkeys(v.message for v in initial)),
        summary="结构检查后调整了景点安排",
        before=[_day_text(before.days[i]) for i in days], after=[_day_text(after.days[i]) for i in days],
        basis=[_basis(after, i) for i in days],
        before_count=len(initial), after_count=len(remaining)))

"""Pure schedule calculations. A missing duration is never a zero-minute leg."""
import re
from datetime import date, datetime, timedelta, timezone

from ..models.schemas import DayPlan, DayTimeline, TripWarning
from .opening_hours import opening_warning, visit_schedule

CHINA_TZ = timezone(timedelta(hours=8))
TIME_CONFLICTS = {"preference_window", "visit_order", "closed_day", "outside_hours", "insufficient_visit_time",
                  "driving_limit", "day_limit", "previous_day_departure"}


def clock(minutes: int) -> str:
    days, minute = divmod(minutes, 1440)
    prefix = {-1: "前日 ", 0: "", 1: "次日 "}.get(days, f"{days:+d}天 ")
    return f"{prefix}{minute // 60:02d}:{minute % 60:02d}"


def minutes(value: str) -> int:
    return int(value[:2]) * 60 + int(value[3:])


def schedule_for(day: DayPlan, index: int):
    hours = day.attractions[index].opening_hours
    fetched = datetime.fromisoformat(hours.fetched_at).astimezone(CHINA_TZ).date() if hours.fetched_at else None
    return visit_schedule(hours.weekly_text, hours.today_text, date.fromisoformat(day.date), fetched)


def windows_for(day: DayPlan, index: int):
    return schedule_for(day, index)[0]


def is_unknown(code: str) -> bool:
    return code.endswith("_unknown") or code in {"location_outlier", "verification_incomplete"}


def warning_kind(code: str) -> str:
    if code in TIME_CONFLICTS:
        return "conflict"
    return "unknown" if is_unknown(code) else "notice"


def build_timeline(day: DayPlan, legs: list[int | None], inbound: int | None, outbound: int | None):
    """An absent endpoint costs zero. A requested but unresolved endpoint costs None.
    On a transfer-only day inbound is the one direct trip and start_time is departure.
    """
    def warn(code, message, index=None):
        day.warnings.append(TripWarning(code=code, message=message, attraction_index=index,
                                        severity="info" if code.endswith("_unknown") else "warning"))

    start = minutes(day.start_time)
    policy = day.timing
    timeline = day.timeline = DayTimeline(inbound_minutes=inbound, outbound_minutes=outbound)
    travel = [inbound, *legs, outbound]
    driving = bool(re.search(r"自驾|驾车|driv|car", day.requested_transport or day.transportation, re.I))
    known_travel = sum(t for t in travel if t is not None)
    if None not in travel:
        timeline.travel_minutes = known_travel
    if inbound is None or outbound is None:
        warn("endpoint_unknown", "起点或终点的接驳耗时待核实，暂不估算全天总时长。")
    if driving and policy.max_driving_minutes and known_travel > policy.max_driving_minutes:
        warn("driving_limit", f"已知驾车至少 {known_travel} 分钟，超出设定的 {policy.max_driving_minutes} 分钟上限。")
    inbound_rest = policy.rest_minutes if driving and inbound and inbound >= 180 else 0
    departure = start
    if day.attractions:
        departure = start - inbound - inbound_rest if inbound is not None else None
    timeline.break_minutes = inbound_rest
    if departure is not None:
        timeline.suggested_departure = clock(departure)
        if departure < 0:
            warn("previous_day_departure", "按首站抵达时间需前一天出发，请调整首站时间或过夜地。")

    cursor = start
    meals = {m.type for m in day.meals}
    pending = [(720, "lunch"), (1080, "dinner")]
    if "breakfast" in meals:
        timeline.break_minutes += policy.meal_minutes
    for i, stop in enumerate(day.attractions):
        travel_time = legs[i-1] if i else None
        stop.travel_minutes = travel_time
        stop.travel_source = "amap" if travel_time is not None else "unknown"
        if i:
            if travel_time is None:
                cursor = None
                warn("travel_unknown", f"前往{stop.name}的交通耗时待核实，后续到达时间暂不估算。", i)
            elif cursor is not None:
                cursor += travel_time
            if travel_time is not None and travel_time > 90:
                warn("long_transfer", f"前往{stop.name}的交通约 {travel_time} 分钟，路程较长。", i)
        window = stop.visit_window
        if any(v in stop.follows for v in (s.visit_id for s in day.attractions[i+1:])):
            warn("visit_order", f"{stop.name}与指定的先后顺序冲突。", i)
        duration = max(1, min(stop.visit_duration, 1440))
        pause = day.wait_before.get(i, 0)
        if cursor is not None and i:
            for at, slot in pending:
                if slot in meals and cursor + duration > at and cursor >= at - 30:
                    pause += policy.meal_minutes
                    meals.remove(slot)
            if driving and travel_time and travel_time >= 180:
                pause += policy.rest_minutes
        # A short wait may satisfy an arrival preference. Never infer a missing leg.
        if window and i and cursor is not None and 0 < window.earliest - cursor - pause <= 60:
            pause = window.earliest - cursor
        timeline.break_minutes += pause
        if day.wait_before.get(i, 0) > 30:
            warn("long_wait", f"{stop.name}需要等候 {day.wait_before[i]} 分钟，建议调整抵达时刻或游览顺序。", i)
        if cursor is not None:
            cursor += pause
        # Gate waiting consumes time but does not shift the requested first arrival.
        arrival = start if not i else cursor
        stop.estimated_arrival = clock(arrival) if arrival is not None else None
        end = cursor + duration if cursor is not None else None
        stop.estimated_departure = clock(end) if end is not None else None
        if window:
            if cursor is None:
                warn("preference_unknown", f"{stop.name}能否在{window.label}抵达待核。", i)
            elif not window.earliest <= arrival <= window.latest:
                code = "preference_window" if window.explicit else "description_time_unknown"
                warn(code, f"{stop.name}预计{clock(arrival)}抵达，与{window.label}安排不符。", i)
        windows, cutoff = schedule_for(day, i)
        if cursor is not None:
            code, detail = opening_warning(windows, cursor, end)
            if cutoff is not None and cursor > cutoff:
                code, detail = "outside_hours", f"预计抵达晚于最晚入场时间 {clock(cutoff)}，请调整顺序。"
        elif windows is None or windows == []:
            code, detail = opening_warning(windows, 0, 0)
        else:
            code, detail = "arrival_unknown", "已有开放时间，但到达时间待核实。"
        if code:
            warn(code, f"{stop.name}：{detail}", i)
        cursor = end

    # Breakfast precedes departure. Unused lunch/dinner slots follow the last stop.
    tail = len(meals & {"lunch", "dinner"}) * policy.meal_minutes
    if driving and outbound and outbound >= 180:
        tail += policy.rest_minutes
    timeline.break_minutes += tail
    if not day.attractions:
        tail += inbound_rest
        cursor = start + inbound if inbound is not None else None
    finish = cursor + outbound + tail if cursor is not None and outbound is not None else None
    if finish is not None:
        timeline.estimated_finish = clock(finish)
    load = known_travel + sum(max(1, min(a.visit_duration, 1440)) for a in day.attractions) + timeline.break_minutes
    if timeline.travel_minutes is not None:
        timeline.total_minutes = load
    if policy.max_day_minutes and load > policy.max_day_minutes:
        warn("day_limit", f"当日安排至少 {load} 分钟，超出设定的 {policy.max_day_minutes} 分钟上限。")
    if load > 600 or (finish is not None and finish > 1260):
        warn("busy_day", "当天游览和交通时间较长，建议预留休息时间或减少景点。")
    codes = {w.code for w in day.warnings}
    if codes & TIME_CONFLICTS:
        timeline.status = "FAIL_HARD"
    elif not any(is_unknown(c) for c in codes):
        timeline.status = "PASS"
    if day.attractions or day.is_transfer_day:
        day.warnings.append(TripWarning(code="estimate_notice", severity="info",
            message=f"按现有起终点估算，用餐、休息和等待共预留 {timeline.break_minutes} 分钟，不含排队及餐厅绕行。开放时间以官方公告为准。"))

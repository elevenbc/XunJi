"""Keep generated route hints separate from the traveler's own trip boundaries."""
import re

from ..models.schemas import TripPlan, TripRequest

_FIXED = re.compile(r"\d{1,2}\s*[:：点时]|[一二三四五六七八九十两]+点|预约|已订|固定时间|准时|航班|车次")


def apply_trip_access(plan: TripPlan, request: TripRequest, brief, *, legacy=False):
    if not plan.days:
        return
    for day in plan.days:
        day.start_source = day.end_source = "generated"
        if request.first_arrival and day.attractions:
            day.start_time = request.first_arrival
        day.flexible_start = bool(day.attractions and request.flexible_start and not request.first_arrival
                                  and day.start_time == "09:00" and not _FIXED.search(request.free_text_input or ""))

    # Do not end at the last attraction (or an invented transfer point) and silently
    # restart the next day at a different hotel. Preserve independent user stops.
    for evening, morning in zip(plan.days, plan.days[1:]):
        hotel = evening.hotel
        if not hotel or not hotel.poi_id or not hotel.location or legacy:
            continue
        zone, end = evening.overnight_zone, evening.end_anchor
        if morning.start_anchor and morning.start_anchor not in (zone, hotel.name):
            continue
        last = evening.attractions[-1] if evening.attractions else None
        repeats_last = bool(last and end and end in (last.name, last.name_zh))
        if end and end in (request.free_text_input or "") and not repeats_last:
            continue
        if end and end == zone:
            continue
        if (not end or repeats_last
                or (not last and evening.day_type in {"arrival", "transfer"})):
            evening.end_anchor = zone or hotel.name
            # The skeleton distance was calculated to the overnight zone, as was
            # breakfast recall. check_day binds that zone to the exact hotel.
            if not zone:
                evening.transfer_info = ""

    if request.access.mode == "visits":
        indices = [i for i, day in enumerate(plan.days) if day.attractions]
        if not indices:
            raise ValueError("没有游览站点，无法按首末景点计算接驳范围")
        for i, day in enumerate(plan.days):
            if i <= indices[0]:
                day.start_source, day.start_anchor = "visits", None
            if i >= indices[-1]:
                day.end_source, day.end_anchor = "visits", None
            if i < indices[0] or i > indices[-1]:
                day.start_source = day.end_source = "visits"
                day.start_anchor = day.end_anchor = None
            if i <= indices[0] or i >= indices[-1]:
                day.transfer_info = ""
        return

    for day, side, supplied, parsed in (
        (plan.days[0], "start", request.access.origin, brief.origin_hub),
        (plan.days[-1], "end", request.access.destination, brief.destination_hub),
    ):
        hint = getattr(day, side + "_anchor")
        if supplied or parsed:
            setattr(day, side + "_anchor", supplied or parsed)
            source = "form" if supplied else "notes"
        elif legacy and not hint and "access" not in request.model_fields_set:
            source = "legacy"
        else:
            # Retain a hint only for the chooser. It must never become a confirmed leg.
            source = "pending"
            day.transfer_info = ""
        setattr(day, side + "_source", source)


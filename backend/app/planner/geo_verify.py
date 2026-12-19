"""Check each day's coordinates before routing, without relying on the LLM."""
import asyncio
from datetime import datetime, timezone
from statistics import median

from loguru import logger

from ..models.schemas import DayPlan, Location, POIInfo, SourceReference, TripPlan, TripWarning
from ..services.geo import haversine_meters, is_domestic
from .candidates import amap_evidence, is_attraction_poi, normalize_poi_name


def _point(location: Location):
    return location.longitude, location.latitude


def _km(a, b):
    return haversine_meters(a, b) / 1000


def _consensus(points):
    # Do not average unrelated clusters (e.g. two different 月亮湾).
    if not points:
        return None
    clusters = {tuple(q for q in points if _km(p, q) <= 40) for p in points}
    largest = max(map(len, clusters))
    leaders = [group for group in clusters if len(group) == largest]
    if len(leaders) != 1:
        return None
    return tuple(median(axis) for axis in zip(*leaders[0]))


async def _geocode(service, name, city):
    if not name or not callable(getattr(service, "ageocode", None)):
        return None
    try:
        loc = await service.ageocode(name, city)
        if isinstance(loc, Location) and is_domestic(*_point(loc)):
            return _point(loc)
    except Exception as exc:
        logger.warning("stage=geo_anchor error={}", type(exc).__name__)
    return None


def _best(hits, name, anchor, city):
    target = normalize_poi_name(name)
    ranked = []
    for hit in hits or []:
        if not isinstance(hit, POIInfo) or not is_domestic(*_point(hit.location)) or not is_attraction_poi(hit):
            continue
        candidate = normalize_poi_name(hit.name)
        if not target or target not in candidate:
            continue
        distance = _km(anchor, _point(hit.location))
        same_city = bool(city and hit.cityname and city.removesuffix("市") == hit.cityname.removesuffix("市"))
        # A prefecture can span hundreds of kilometres. Never let its name
        # override a clearly implausible distance.
        if distance <= 80 or (same_city and distance <= 120):
            ranked.append(((distance > 80, candidate != target, distance), hit))
    return min(ranked, key=lambda item: item[0])[1] if ranked else None


async def _replacement(service, zone, city, name, anchor):
    if not callable(getattr(service, "asearch_poi", None)):
        return None
    terms = dict.fromkeys(f"{area} {name}".strip() for area in (zone, city) if area)
    for limited in (True, False):
        for term in terms:
            try:
                hits = await service.asearch_poi(term, city=city, citylimit=limited, limit=5)
                match = _best(hits, name, anchor, city)
                if match:
                    return match
            except Exception as exc:
                logger.warning("stage=geo_relocate error={}", type(exc).__name__)
    return None


async def verify_day_locations(day: DayPlan, amap_service, *, route_mode=None, fallback_city="") -> DayPlan:
    """Mutate the supplied draft. Keep prior location warnings if no anchor is available."""
    if not day.attractions:
        return day
    city = day.city or fallback_city
    flagged = {w.attraction_index for w in day.warnings if w.code == "location_outlier"}
    points = [_point(stop.location) for i, stop in enumerate(day.attractions)
              if stop.poi_id and i not in flagged and is_domestic(*_point(stop.location))]
    anchor = _consensus(points)
    if not anchor:
        anchor = await _geocode(amap_service, day.zone or city, city)
        if not anchor and day.zone and day.zone != city:
            anchor = await _geocode(amap_service, city, city)
    if not anchor:
        return day

    regional = route_mode in ("regional_loop", "province", "region", "regional")
    threshold = 120 if regional else 80
    transfer = day.is_transfer_day or day.day_type in ("mixed", "transfer")
    corridor = None
    day.warnings = [w for w in day.warnings if w.code != "location_outlier"]
    for i, stop in enumerate(day.attractions):
        point = _point(stop.location)
        distance = _km(anchor, point)
        if distance <= threshold:
            continue
        if transfer and stop.poi_id and day.start_anchor and (day.end_anchor or day.overnight_zone):
            if corridor is None:
                corridor = await asyncio.gather(
                    _geocode(amap_service, day.start_anchor, city),
                    _geocode(amap_service, day.end_anchor or day.overnight_zone, city))
            start, end = corridor
            if start and end and _km(start, point) + _km(point, end) <= _km(start, end) + 20:
                continue
        hit = await _replacement(amap_service, day.zone, city, stop.name, anchor)
        if hit:
            stop.location, stop.address, stop.poi_id = hit.location, hit.address, hit.id
            stop.name_zh = hit.name
            evidence = amap_evidence(hit, datetime.now(timezone.utc).isoformat())
            stop.sources = [s for s in stop.sources if s.kind != "amap"]
            stop.sources.append(SourceReference(**evidence["sources"][0]))
            logger.bind(stage="geo_relocate", day_index=day.day_index, attraction_index=i,
                        poi_id=hit.id, distance_km=round(distance)).info(
                "stage=geo_relocate day={} name={} distance_km={} poi_id={}",
                day.day_index + 1, stop.name, round(distance), hit.id)
        else:
            day.warnings.append(TripWarning(
                code="location_outlier", severity="warning", attraction_index=i,
                message=f"{stop.name} 定位疑似偏离当日片区（约 {round(distance)} km），请点击「编辑/纠偏」重新定位",
            ))
    return day


def plan_mode(plan: TripPlan):
    return "regional_loop" if plan.scope in ("province", "region") else plan.route_mode


async def verify_and_relocate_plan_locations(plan: TripPlan, amap_service, *, route_mode=None) -> TripPlan:
    for day in plan.days:
        await verify_day_locations(day, amap_service, route_mode=route_mode or plan_mode(plan), fallback_city=plan.city)
    return plan

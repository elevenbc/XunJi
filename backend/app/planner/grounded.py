"""Request-scoped AMap access and bounded, deduplicated searches after routing."""

import asyncio
from copy import deepcopy
from datetime import datetime, timezone
from time import perf_counter

from loguru import logger

from ..services.geo import haversine_meters, is_domestic, is_geocodable
from .assembler import area_key
from .candidates import amap_evidence, classify_poi_role


class MapQueries:
    def __init__(self, service, deadline, *, reuse=False):
        self.cache = {} if reuse else None
        self.service = service
        self.deadline = deadline
        self.limit = asyncio.Semaphore(6)
        self.anchors = {}
        self.loop = asyncio.get_running_loop()

    async def call(self, method, *args, **kwargs):
        if method == "ageocode" and not is_geocodable(args[0] if args else kwargs.get("address")):
            return None
        query = getattr(self.service, method, None)
        if not callable(query):
            return None
        async with self.limit:
            key = (method, repr(args), repr(sorted(kwargs.items()))) if self.cache is not None else None
            if self.cache is not None and key in self.cache:
                return deepcopy(self.cache[key])
            if perf_counter() >= self.deadline:
                return None
            try:
                result = await query(*args, **kwargs)
                if self.cache is not None and result is not None:
                    self.cache[key] = deepcopy(result)
                return result
            except Exception as exc:
                logger.warning("Map query failed method={} error={}", method, type(exc).__name__)
                return None

    def geocode_from_worker(self, name, city):
        # XHS extraction fans out in worker threads. Keep the semaphore on its owning loop.
        remaining = self.deadline - perf_counter()
        if remaining <= 0 or self.loop.is_closed():
            return None
        future = asyncio.run_coroutine_threadsafe(self.call("ageocode", name, city), self.loop)
        location = future.result(timeout=remaining)
        return location.model_dump() if location else None

    def search_from_worker(self, keywords, city):
        remaining = self.deadline - perf_counter()
        if remaining <= 0 or self.loop.is_closed():
            return []
        future = asyncio.run_coroutine_threadsafe(self.call("asearch_poi", keywords, city, limit=10), self.loop)
        return future.result(timeout=remaining) or []


async def grounded_recall(skeleton, brief, registry, maps, weather):
    bases, zones, searches = {}, {}, {}
    meals = {"breakfast": {}, "lunch": {}, "dinner": {}}

    def query(role, term, region, zone, slots=()):
        searches.setdefault((role, term, region), (zone, list(slots)))

    for i, day in enumerate(skeleton.days):
        zone = day.zone or day.city
        base = day.overnight_zone or (day.city if i < len(skeleton.days)-1 else "")
        if base:
            bases.setdefault(area_key(base), (base, day.city))
            meals["breakfast"].setdefault(base, day.city)
            meals["dinner"].setdefault(base, day.city)
        meals["lunch"].setdefault(zone, day.city)
        if day.day_type not in ("transfer", "rest"):
            zones.setdefault((zone, day.city), day)
        for term in day.sub_attraction_queries[:3]:
            if term.strip() and not any(w in term for w in brief.exclusions):
                query("attraction", term, day.city, zone)

    for zone, city in zones:
        query("attraction", zone + " 景点", city, zone)
    # Focus and activity searches are independent of the general zone quota.
    for term in dict.fromkeys([*brief.priority_spots[:6], *brief.activities[:4]]):
        day = next((d for d in skeleton.days if term in " ".join([d.zone, *d.focus_goals, *d.sub_attraction_queries])), None)
        if day:
            query("attraction", "滑雪场" if term == "滑雪" else term, day.city, day.zone)
    for base, city in bases.values():
        query("hotel", base + " 酒店 民宿", city, base)
    for slot, label in (("breakfast", "早餐"), ("lunch", "午餐"), ("dinner", "晚餐")):
        for zone, city in list(meals[slot].items())[:8]:
            query("meal", f"{zone} {label} 本地餐厅", city, zone, [slot])

    known = {area_key(c) for c in weather}
    cities = {}
    for d in skeleton.days:
        cities.setdefault(area_key(d.city), d.city)
    missing = [city for key, city in list(cities.items())[:5] if key not in known]
    results = await asyncio.gather(
        *(maps.call("aget_weather", city) for city in missing),
        *(maps.call("asearch_poi", term, region, limit=4) for _, term, region in searches),
    )
    for city, forecasts in zip(missing, results):
        weather[city] = forecasts or []
    now = datetime.now(timezone.utc).isoformat()
    # Assign IDs in query order, independent of network completion order.
    for ((role, term, region), (zone, slots)), hits in zip(searches.items(), results[len(missing):]):
        for hit in (hits or [])[:4]:
            if (not is_domestic(hit.location.longitude, hit.location.latitude)
                    or classify_poi_role(hit, allow_shopping=registry.allow_shopping) != role):
                continue
            if role == "attraction" and any(w in hit.name for w in brief.exclusions):
                continue
            if role in ("hotel", "meal") and hit.cityname and not any(
                area_key(name) in {area_key(region), area_key(zone)} for name in (hit.cityname, hit.adname or "")
            ) and zone not in hit.name + hit.address:
                continue
            anchor = maps.anchors.get((zone, region))
            if anchor and role in ("hotel", "meal") and haversine_meters(
                (anchor.longitude, anchor.latitude), (hit.location.longitude, hit.location.latitude)
            ) > 30000:
                continue
            data = dict(amap_evidence(hit, now), role=role, zones=[zone], meal_types=slots, channels=["grounded_map"])
            registry.register_evidence(region, hit.name, data)

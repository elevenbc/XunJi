"""国内景点、接驳、营业时间和日程核验。"""
import asyncio
import math
import re
from datetime import datetime
from difflib import SequenceMatcher
from typing import Optional

import httpx

from ..models.schemas import Attraction, Budget, DayPlan, Location, OpeningHoursInfo, SourceReference, TripPlan
from ..planner.candidates import is_attraction_poi, normalize_poi_name
from ..planner.geo_verify import plan_mode, verify_day_locations
from .amap_service import AmapService
from .geo import haversine_meters, is_domestic
from .timeline import CHINA_TZ, build_timeline


def china_now() -> str:
    return datetime.now(CHINA_TZ).isoformat(timespec="seconds")


def _text(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def match_poi(attraction: Attraction, pois: list[dict], city: str = "", *,
              allow_distant_exact: bool = False) -> Optional[dict]:
    """名称、行政区与坐标共同消歧；不把首条搜索结果直接当成目标。"""
    target = normalize_poi_name(attraction.name_zh or attraction.name)
    best, best_score = None, 0.0
    distant = []
    for poi in pois:
        if not isinstance(poi, dict):
            continue
        poi_city = _text(poi.get("cityname")) or _text(poi.get("pname"))
        if city and poi_city and re.search(r"[\u4e00-\u9fff]", city):
            region = city.removesuffix("市")
            if region not in poi_city and poi_city.removesuffix("市") not in region:
                continue
        name = _text(poi.get("name"))
        if not is_attraction_poi(name, _text(poi.get("type")), _text(poi.get("typecode")), allow_shopping=True):
            continue
        candidate = normalize_poi_name(name)
        score = SequenceMatcher(None, target, candidate).ratio()
        if not target or score < 0.8:
            continue
        try:
            lon, lat = map(float, poi["location"].split(","))
            if not is_domestic(lon, lat):
                continue
            separation = haversine_meters(
                (attraction.location.longitude, attraction.location.latitude), (lon, lat)
            )
            if separation > 2000:
                # A regional query may start with an inaccurate model coordinate.
                # Accept only a unique domestic name match, never a fuzzy remote hit.
                if allow_distant_exact and target == candidate and target not in {"公园", "古镇", "博物馆", "景区"}:
                    distant.append(poi)
                continue
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
        if score > best_score:
            best, best_score = poi, score
    return best or (distant[0] if len(distant) == 1 else None)


class DomesticMapClient:
    def __init__(self, api_key: Optional[str] = None):
        self.amap = AmapService(api_key)
        self.route_mode = None
        self.client = httpx.AsyncClient(timeout=6, trust_env=False)
        self.limit = asyncio.Semaphore(5)
        self.poi_cache: dict[tuple, Optional[dict]] = {}
        self.route_cache: dict[tuple, Optional[int]] = {}
        self.anchors: dict[tuple, Location | None] = {}
        self.hotel_cache: dict[tuple, Location | None] = {}

    def retry_missing(self, days):
        """Keep successful responses in this request's caches. Retry each gap once."""
        names = {(d.city, a.name_zh or a.name) for d in days for w in d.warnings
                 if w.code == "hours_unknown" and w.attraction_index is not None
                 for a in [d.attractions[w.attraction_index]]}
        for cache in (self.route_cache, self.anchors, self.poi_cache, self.hotel_cache):
            for key, value in list(cache.items()):
                if value is None or (cache is self.poi_cache and key[:2] in names):
                    del cache[key]

    async def anchor(self, name, city):
        if (name, city) not in self.anchors:
            self.anchors[name, city] = await self.amap.ageocode(name, city)
        return self.anchors[name, city]

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        await self.client.aclose()

    async def _get(self, path: str, params: dict) -> dict:
        async with self.limit:
            return await self.amap.request(self.client, path, params)

    async def lookup(self, attraction: Attraction, city: str) -> Optional[dict]:
        cache_key = (city, attraction.name_zh or attraction.name, attraction.poi_id,
                     attraction.location.longitude, attraction.location.latitude)
        if cache_key not in self.poi_cache:
            params = {"keywords": attraction.name_zh or attraction.name, "show_fields": "business", "page_size": 5}
            result = await self._get("v5/place/text", {**params, "region": city, "city_limit": "true"})
            match = match_poi(attraction, result.get("pois") or [], city)
            if not match:
                result = await self._get("v5/place/text", {**params, "city_limit": "false"})
                match = match_poi(attraction, result.get("pois") or [], allow_distant_exact=not attraction.poi_id)
            self.poi_cache[cache_key] = match
            if match and match.get("id"):
                self.poi_cache[city, cache_key[1], match["id"], *cache_key[3:]] = match
        return self.poi_cache[cache_key]

    async def lookup_hotel(self, name: str, city: str) -> Optional[Location]:
        if (name, city) not in self.hotel_cache:
            self.hotel_cache[name, city] = await self._find_hotel(name, city)
        return self.hotel_cache[name, city]

    async def _find_hotel(self, name, city):
        result = await self._get("v5/place/text", {
            "keywords": name, "region": city, "city_limit": "true", "page_size": 3,
        })
        for poi in result.get("pois") or []:
            if not isinstance(poi, dict):
                continue
            try:
                lon, lat = map(float, _text(poi.get("location")).split(","))
            except ValueError:
                continue
            if is_domestic(lon, lat):
                return Location(longitude=lon, latitude=lat)
        return None

    async def travel(self, origin: str, destination: str, city: str, transportation: str) -> Optional[int]:
        if re.search(r"混合|mixed|骑行|bicycl", transportation, re.I):
            return None
        if re.search(r"公交|公共|地铁|transit|public", transportation, re.I):
            mode = "transit"
        elif re.search(r"步行|walk", transportation, re.I):
            mode = "walking"
        elif re.search(r"自驾|驾车|出租|打车|包车|driv|taxi|car", transportation, re.I):
            mode = "driving"
        else:
            return None
        cache_key = (origin, destination, city, mode)
        if cache_key not in self.route_cache:
            if mode == "transit":
                data = await self._get("v3/direction/transit/integrated", {
                    "origin": origin, "destination": destination, "city": city, "cityd": city,
                })
                routes = (data.get("route") or {}).get("transits") or []
            else:
                data = await self._get(f"v3/direction/{mode}", {"origin": origin, "destination": destination})
                routes = (data.get("route") or {}).get("paths") or []
            try:
                duration = int(routes[0]["duration"])
                self.route_cache[cache_key] = math.ceil(duration / 60) if duration >= 0 else None
            except (IndexError, KeyError, TypeError, ValueError):
                self.route_cache[cache_key] = None
        return self.route_cache[cache_key]


async def _fill_hotel_location(day: DayPlan, city: str, maps: DomesticMapClient) -> None:
    hotel = day.hotel
    if not hotel or not hotel.name.strip():
        return
    if hotel.location and is_domestic(hotel.location.longitude, hotel.location.latitude):
        return
    try:
        location = await maps.lookup_hotel(hotel.name.strip(), city)
    except Exception:
        # 未知接驳由时间轴明确标注，不使用模型估算兜底。
        return
    if location is not None:
        hotel.location = location


def _coordinates(point):
    if point and is_domestic(point.longitude, point.latitude):
        return f"{point.longitude},{point.latitude}"


async def _endpoint(hotel, name, city, maps):
    if hotel and _coordinates(hotel.location):
        return _coordinates(hotel.location)
    if name and hasattr(maps, "anchor"):
        try:
            return _coordinates(await maps.anchor(name, city))
        except Exception:
            return None


async def check_day(day: DayPlan, city: str, maps: DomesticMapClient, *,
                    previous: DayPlan | None = None, verify_geo: bool = True) -> DayPlan:
    """保留首站抵达时刻。前一晚酒店、当晚酒店和显式枢纽用作接驳端点。"""
    checked = day.model_copy(deep=True)
    checked.warnings = [w for w in checked.warnings if w.code == "location_outlier"]
    if verify_geo:
        await verify_day_locations(checked, getattr(maps, "amap", maps),
                                   route_mode=getattr(maps, "route_mode", None), fallback_city=city)
    flagged = {w.attraction_index for w in checked.warnings}
    checked.schedule_checked_at = china_now()
    checked.schedule_stale = False
    pois, _ = await asyncio.gather(
        asyncio.gather(*(maps.lookup(a, city) if i not in flagged else asyncio.sleep(0, result=None)
                         for i, a in enumerate(checked.attractions)), return_exceptions=True),
        _fill_hotel_location(checked, city, maps),
    )
    pois = [match_poi(stop, [poi]) if isinstance(poi, dict) else None
            for stop, poi in zip(checked.attractions, pois)]
    for attraction, poi in zip(checked.attractions, pois):
        hours = attraction.opening_hours = OpeningHoursInfo(fetched_at=checked.schedule_checked_at)
        if poi:
            business = poi.get("business") if isinstance(poi.get("business"), dict) else {}
            hours.weekly_text = _text(business.get("opentime_week"))
            hours.today_text = _text(business.get("opentime_today"))
            hours.status = "available" if hours.weekly_text or hours.today_text else "unknown"
            if poi_id := _text(poi.get("id")):
                attraction.poi_id = poi_id
                attraction.sources = [s for s in attraction.sources if s.kind != "amap"]
                attraction.sources.append(SourceReference(
                    kind="amap", title=f"高德地图 · {poi['name']}",
                    url=f"https://www.amap.com/detail/{attraction.poi_id}", fetched_at=checked.schedule_checked_at,
                ))

    start_hotel = previous.hotel if previous else None
    end_hotel = checked.hotel
    if start_hotel and day.start_anchor and day.start_anchor not in (previous.overnight_zone, start_hotel.name):
        start_hotel = None
    if end_hotel and day.end_anchor and day.end_anchor not in (day.overnight_zone, end_hotel.name):
        end_hotel = None
    start_name = day.start_anchor or (previous.overnight_zone if previous else "")
    end_name = day.end_anchor or day.overnight_zone
    origin, destination = await asyncio.gather(
        _endpoint(start_hotel, start_name, previous.city if previous else city, maps),
        _endpoint(end_hotel, end_name, city, maps),
    )

    async def leg(a, b):
        if not a or not b:
            return None
        try:
            return await maps.travel(a, b, city, day.transportation)
        except Exception:
            return None

    if pois:
        points = [p["location"] if p else None for p in pois]
        first, last, *legs = await asyncio.gather(
            leg(origin, points[0]) if start_hotel or start_name or day.is_transfer_day else asyncio.sleep(0, result=0),
            leg(points[-1], destination) if end_hotel or end_name else asyncio.sleep(0, result=0),
            *(leg(a, b) for a, b in zip(points, points[1:])),
        )
    else:
        # 转场日只计算一次完整路段，绝不再叠加骨架估算。
        first = await leg(origin, destination) if day.is_transfer_day or start_name or end_name else 0
        last, legs = 0, []
    build_timeline(checked, legs, first, last)
    return checked


async def check_days(plan: TripPlan, indices, maps, *, verify_geo=True) -> TripPlan:
    """Use one request's caches across verification and speculative edits."""
    result = plan.model_copy(deep=True)
    maps.route_mode = plan_mode(plan)
    indices = sorted(set(indices))
    # A newly located overnight stay is also the following day's departure point.
    for i in indices:
        day = result.days[i]
        if i + 1 in indices and day.hotel and not day.hotel.location:
            await _fill_hotel_location(day, day.city or plan.city, maps)
    for offset in range(0, len(indices), 3):
        batch = indices[offset:offset + 3]
        days = await asyncio.gather(*(check_day(result.days[i], result.days[i].city or result.city, maps,
            previous=result.days[i-1] if i else None, verify_geo=verify_geo) for i in batch))
        for index, day in zip(batch, days):
            result.days[index] = day
    return result


async def check_plan(plan: TripPlan, day_index: Optional[int] = None) -> TripPlan:
    async with DomesticMapClient() as maps:
        return await check_days(plan, [day_index] if day_index is not None else range(len(plan.days)), maps)


def recalculate_budget(plan: TripPlan) -> None:
    budget = plan.budget.model_copy() if plan.budget else Budget()
    budget.total_attractions = round(sum(a.ticket_price for d in plan.days for a in d.attractions), 2)
    budget.total_hotels = round(sum(d.hotel.estimated_cost if d.hotel else d.accommodation_cost for d in plan.days), 2)
    budget.total_meals = round(sum(m.estimated_cost for d in plan.days for m in d.meals), 2)
    budget.total = round(budget.total_attractions + budget.total_hotels + budget.total_meals
        + budget.total_transportation + budget.total_inter_city_transport, 2)
    plan.budget = budget

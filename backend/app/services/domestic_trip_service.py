"""国内景点、接驳、营业时间和日程核验。"""
import asyncio
import math
import re
from datetime import datetime
from difflib import SequenceMatcher
from typing import Optional

import httpx

from ..models.schemas import Attraction, Budget, DayPlan, Location, OpeningHoursInfo, SourceReference, TripPlan, TripWarning
from ..planner.candidates import is_attraction_poi, normalize_poi_name
from ..planner.geo_verify import plan_mode, verify_day_locations
from .amap_service import AmapService
from .endpoints import coordinates as _coordinates, map_candidates, resolve_endpoint, same_place_id, suspicious_duration
from .hours_cache import HoursCache
from .geo import haversine_meters, is_domestic, is_geocodable
from .timeline import CHINA_TZ, build_timeline

_TRANSIT = re.compile(r"公交|公共|地铁|transit|public", re.I)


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
        if (re.fullmatch(r"[A-Za-z0-9]{6,24}", attraction.poi_id or "")
                and poi.get("id") and attraction.poi_id != poi["id"]):
            continue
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
        self.route_cache: dict[tuple, tuple[int, str] | None] = {}
        self.anchors: dict[tuple, Location | None] = {}
        self.hours_cache = HoursCache()
        self.hubs, self.place_ids = {}, {}
        self.checked_anchors = set()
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

    async def _place_rows(self, name, city):
        if (name, city) not in self.place_ids:
            data = await self._get("v5/place/text", {
                "keywords": name, "region": city, "city_limit": "true", "page_size": 5,
            })
            self.place_ids[name, city] = data.get("pois") or []
        return self.place_ids[name, city]

    async def exact_place(self, name, city, at=None, visit_id=None, visit_point=None):
        return same_place_id(await self._place_rows(name, city), name, city, at, visit_id, visit_point)

    async def named_hotel(self, name, city):
        rows = [r for r in await self._place_rows(name, city) if isinstance(r, dict)
                and str(r.get("typecode")).startswith("10") and r.get("name") == name]
        if len(rows) == 1 and rows[0].get("id"):
            lon, lat = map(float, rows[0]["location"].split(","))
            if is_domestic(lon, lat):
                return rows[0]["id"], Location(longitude=lon, latitude=lat)
        return None, None

    async def transport_poi(self, name, city):
        regional = self.route_mode in {"regional_loop", "province", "regional"}
        key = (name, city, regional)
        if key not in self.hubs:
            data = await self._get("v5/place/text", {
                "keywords": name, "region": city, "city_limit": "true", "page_size": 10,
            })
            local = data.get("pois") or []
            result = map_candidates(local, name, city)
            # Multiple local identities remain ambiguous even if the broader query drops one.
            if (not result[0] and name not in result[2] and len(name) >= 6
                    and name.endswith(("机场", "航站楼", "火车站", "高铁站"))):
                other = await self._get("v5/place/text", {
                    "keywords": name, "city_limit": "false", "page_size": 10,
                })
                rows = other.get("pois") or []
                match = map_candidates(rows, name, "")
                if match[0]:
                    candidate = next(r for r in rows if isinstance(r, dict) and r.get("id") == match[0])
                    if regional or self._near_city(candidate, match[1], city, local):
                        result = match
                elif match[2]:
                    result = match
            self.hubs[key] = result
        return self.hubs[key]

    def _near_city(self, candidate, location, city, local):
        """Use independent city evidence, never the requested hub's own rough geocode."""
        region = city.removesuffix("市")
        points = [(p.longitude, p.latitude) for (label, area), p in self.anchors.items()
                  if p and area.removesuffix("市") == region and label != candidate["name"]
                  and (label.removesuffix("市") == region or (label, area) in self.checked_anchors)]
        provinces = set()
        province_codes = set()
        for row in [*local, *self.poi_cache.values()]:
            if not isinstance(row, dict) or _text(row.get("cityname")).removesuffix("市") != region:
                continue
            if province := _text(row.get("pname")):
                provinces.add(province)
            if code := _text(row.get("pcode")) or _text(row.get("adcode")):
                province_codes.add(code[:2])
            try:
                lon, lat = map(float, _text(row.get("location")).split(","))
            except ValueError:
                continue
            if is_domestic(lon, lat):
                points.append((lon, lat))
        province = _text(candidate.get("pname"))
        code = _text(candidate.get("pcode")) or _text(candidate.get("adcode"))
        if ((province and provinces and provinces != {province})
                or (code and province_codes and province_codes != {code[:2]})):
            return False
        target = (location.longitude, location.latitude)
        return any(haversine_meters(point, target) <= 120_000 for point in points)

    async def anchor(self, name, city):
        if not is_geocodable(name):
            return None
        key = (name, city)
        if key in self.checked_anchors and key in self.anchors:
            return self.anchors[key]
        # The skeleton may have used a city centre or a similar bus stop for rough estimates.
        # Only a sufficiently specific, matching address can substantiate a final connection.
        params = {"address": name}
        if city:
            params["city"] = city.rsplit("-", 1)[-1].strip()
        data = await self._get("v3/geocode/geo", params)
        matches = set()
        for row in data.get("geocodes") or []:
            if not isinstance(row, dict) or row.get("level") in ("国家", "省", "市", "区县", "乡镇"):
                continue
            if name not in _text(row.get("formatted_address")):
                continue
            try:
                lon, lat = map(float, _text(row.get("location")).split(","))
            except ValueError:
                continue
            if is_domestic(lon, lat):
                matches.add((lon, lat))
        result = None
        if len(matches) == 1:
            lon, lat = matches.pop()
            result = Location(longitude=lon, latitude=lat)
        self.checked_anchors.add(key)
        self.anchors[key] = result
        return result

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
            match = None
            if attraction.poi_id and re.fullmatch(r"[A-Za-z0-9]{6,24}", attraction.poi_id):
                cached = self.hours_cache and await asyncio.to_thread(self.hours_cache.get, attraction.poi_id)
                if cached and match_poi(attraction, [cached]):
                    self.poi_cache[cache_key] = cached
                    return cached
                detail = await self._get("v5/place/detail", {"id": attraction.poi_id, "show_fields": "business"})
                match = match_poi(attraction, detail.get("pois") or [])
            if not match:
                result = await self._get("v5/place/text", {**params, "region": city, "city_limit": "true"})
                match = match_poi(attraction, result.get("pois") or [], city)
            if not match:
                result = await self._get("v5/place/text", {**params, "city_limit": "false"})
                match = match_poi(attraction, result.get("pois") or [], allow_distant_exact=not attraction.poi_id)
            self.poi_cache[cache_key] = match
            if match and match.get("id"):
                if self.hours_cache:
                    await asyncio.to_thread(self.hours_cache.put, match)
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
            if poi.get("name") and SequenceMatcher(None, name, poi["name"]).ratio() < .75:
                continue
            try:
                lon, lat = map(float, _text(poi.get("location")).split(","))
            except ValueError:
                continue
            if is_domestic(lon, lat):
                return Location(longitude=lon, latitude=lat)
        return None

    async def travel(self, origin: str, destination: str, city: str, transportation: str) -> Optional[int]:
        leg = await self.travel_leg(origin, destination, city, transportation)
        return leg[0] if leg else None

    async def travel_leg(self, origin, destination, city, transportation) -> tuple[int, str] | None:
        """Cache the verified mode with the duration, never on a shared 'last route' field."""
        if re.search(r"混合|mixed|骑行|bicycl", transportation, re.I):
            return None
        if _TRANSIT.search(transportation):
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
                try:
                    meters = _distance(origin, destination)
                except (ValueError, TypeError, AttributeError):
                    return None
                routes = None
                if meters > 500:
                    data = await self._get("v3/direction/transit/integrated", {
                        "origin": origin, "destination": destination, "city": city, "cityd": city,
                    })
                    routes = (data.get("route") or {}).get("transits")
                if meters <= 500 or (meters <= 1000 and routes == []):
                    leg = await self.travel_leg(origin, destination, city, "步行")
                    self.route_cache[cache_key] = leg
                    return leg
            else:
                data = await self._get(f"v3/direction/{mode}", {"origin": origin, "destination": destination})
                routes = (data.get("route") or {}).get("paths") or []
            try:
                raw = routes[0]["duration"]
                if isinstance(raw, bool):
                    raise ValueError("invalid route duration")
                duration = int(raw)
                actual = {"walking": "步行", "transit": "公共交通", "driving": transportation}[mode]
                self.route_cache[cache_key] = (math.ceil(duration / 60), actual) if duration >= 0 else None
            except (IndexError, KeyError, TypeError, ValueError, OverflowError):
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


def _distance(a, b):
    points = [tuple(map(float, value.split(","))) for value in (a, b)]
    if any(len(p) != 2 or not is_domestic(*p) for p in points):
        raise ValueError("invalid domestic route coordinates")
    return haversine_meters(*points)


def _leg_mode(day, a, b, *, internal=False):
    mode = day.requested_transport or day.transportation
    if re.search(r"自驾|驾车|开车|取车|租车|driv|car", mode, re.I):
        if internal and _distance(a, b) <= 1200 and re.search("步行|步道|徒步|园内|景区内", day.transportation):
            return "步行"
        return "自驾"
    return mode


def _trusted_point(stop):
    # Only accept a coordinate tied to this exact map record, never a bare LLM location.
    if stop.poi_id and any(s.kind == "amap" and s.url == f"https://www.amap.com/detail/{stop.poi_id}"
                           for s in stop.sources):
        return _coordinates(stop.location)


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
            hours.fetched_at = poi.get("_hours_fetched") or checked.schedule_checked_at
            hours.weekly_text = _text(business.get("opentime_week"))
            hours.today_text = _text(business.get("opentime_today"))
            hours.status = "available" if hours.weekly_text or hours.today_text else "unknown"
            if poi_id := _text(poi.get("id")):
                attraction.poi_id = poi_id
                attraction.sources = [s for s in attraction.sources if s.kind != "amap"]
                attraction.sources.append(SourceReference(
                    kind="amap", title=f"高德地图 · {poi['name']}",
                    url=f"https://www.amap.com/detail/{attraction.poi_id}", fetched_at=hours.fetched_at,
                ))

    previous_zone = previous.overnight_zone if previous else ""
    start_name = day.start_anchor or previous_zone
    end_name = day.end_anchor or day.overnight_zone
    direct = not pois and bool(day.is_transfer_day or start_name or end_name or checked.hotel
                               or (previous and previous.hotel))
    start, end = await asyncio.gather(
        resolve_endpoint(start_name, (previous.city if previous else "") or city,
                         previous.hotel if previous else None, previous_zone, maps,
                         required=day.is_transfer_day or direct, source=day.start_source),
        resolve_endpoint(end_name, city, checked.hotel, day.overnight_zone, maps, required=direct,
                         source=day.end_source),
    )
    origin, destination = _coordinates(start.location), _coordinates(end.location)

    def warn_pending():
        for ep, side, title in [(start, "origin", "出发"), (end, "destination", "结束")]:
            if ep.status in {"pending", "conflict"}:
                reason = {"different_hotel": "与已选酒店不一致", "missing_hotel": "缺少具体酒店坐标",
                          "choose_hub": "有多个可能的交通入口", "unconfirmed": "需要补充或确认"}.get(ep.reason, "尚未确认")
                checked.warnings.append(TripWarning(code=f"{side}_unknown",
                    message=f"{title}地点「{ep.display_name or '待定'}」{reason}，请指定具体地点。"))

    async def leg(a, b, index=None):
        if not a or not b:
            return None
        try:
            unbound = (a == origin and start.role != "hotel") or (b == destination and end.role != "hotel")
            internal = index is not None and index > 0
            if (not internal and unbound and not day.is_transfer_day and maps_is_local
                    and _distance(a, b) > 150_000):
                checked.warnings.append(TripWarning(code="anchor_unknown", message="接驳端点偏离当日片区，请核实地点。"))
                return None
            mode = _leg_mode(day, a, b, internal=internal)
            if _TRANSIT.search(mode) and hasattr(maps, "travel_leg"):
                result = await maps.travel_leg(a, b, city, mode)
                duration, mode = result or (None, "")
            else:
                duration = await maps.travel(a, b, city, mode)
            if suspicious_duration(duration, _distance(a, b), mode, maps_is_local and not day.is_transfer_day):
                checked.warnings.append(TripWarning(code="duration_outlier_unknown", attraction_index=index,
                    message=f"路线耗时 {duration} 分钟与路段距离不符，已排除，请核对交通方式和端点。"))
                return None
            if duration is not None and index is not None:
                checked.attractions[index].leg_mode = mode
        except Exception:
            duration = None
        if duration is None:
            checked.warnings.append(TripWarning(code="route_duration_unknown", attraction_index=index,
                message="端点坐标已有，未取得该路段的有效路线耗时。", severity="info"))
        return duration

    maps_is_local = getattr(maps, "route_mode", None) not in {"regional_loop", "province", "regional"}
    if pois:
        points = [p["location"] if p else _trusted_point(stop) if i not in flagged else None
                  for i, (p, stop) in enumerate(zip(pois, checked.attractions))]
        for i, point in enumerate(points):
            checked.attractions[i].leg_mode = ""
            if not point:
                checked.warnings.append(TripWarning(code="poi_location_unknown", attraction_index=i,
                    message=f"{checked.attractions[i].name}缺少可核实的路线坐标。", severity="info"))
        async def connection(ep, point, index):
            if ep.status == "not_required":
                return 0
            stop = checked.attractions[index]
            # Text alone cannot establish identity. Require the map record and a matching point.
            at = _coordinates(ep.location)
            if (point and stop.poi_id and ep.role == "place" and ep.reason in {"map", "unlocated"}
                    and ep.display_name in (stop.name, stop.name_zh) and (pois[index] or _trusted_point(stop))
                    and hasattr(maps, "exact_place")):
                try:
                    exact_id = await maps.exact_place(ep.display_name, city, at, stop.poi_id, point)
                except Exception:
                    exact_id = None
                if exact_id == stop.poi_id:
                    lon, lat = map(float, point.split(","))
                    ep.location, ep.status = Location(longitude=lon, latitude=lat), "verified"
                    ep.poi_name, ep.poi_id = stop.name, stop.poi_id
                    ep.reason, ep.travel_status = "same_poi", "not_required"
                    return 0
                ep.status, ep.reason, ep.location = "conflict", "ambiguous_place", None
                return None
            return await leg(at, point, 0) if index == 0 else await leg(point, at)

        first, last, *legs = await asyncio.gather(
            connection(start, points[0], 0),
            connection(end, points[-1], -1),
            *(leg(a, b, i) for i, (a, b) in enumerate(zip(points, points[1:]), 1)),
        )
    else:
        # 转场日只计算一次完整路段，绝不再叠加骨架估算。
        omitted = start.reason == end.reason == "outside_scope"
        first = await leg(origin, destination) if direct and not omitted else 0
        last, legs = 0, []
    for ep, duration in [(start, first), (end, last if pois else first)]:
        if ep.travel_status != "not_required" and duration is not None:
            ep.travel_status = "verified"
    warn_pending()
    if (checked.hotel and checked.end_source == "generated" and end.status == "verified"
            and end.role != "hotel" and _coordinates(checked.hotel.location) != _coordinates(end.location)):
        checked.warnings.append(TripWarning(code="overnight_link_unknown",
            message="当日终点与推荐住宿不同，未计入两地之间的接驳。"))
    build_timeline(checked, legs, first, last)
    checked.timeline.origin, checked.timeline.destination = start, end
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


def nightly_estimate(accommodation: str) -> float:
    """Planning allowances in CNY per room/night, not live rates from a POI search."""
    if re.search("豪华|高端|奢华|五星", accommodation):
        return 800
    if re.search("舒适|四星", accommodation):
        return 400
    if re.search("经济|快捷|青旅|青年旅舍", accommodation):
        return 200
    return 300  # 特色民宿或未指定档位


def recalculate_budget(plan: TripPlan, *, accommodation: str | None = None) -> None:
    # Only generation supplies a tier. Do not replace a traveler's zero on later edits.
    if accommodation is not None:
        for day in plan.days:
            if day.hotel and not day.hotel.estimated_cost:
                day.hotel.estimated_cost = day.accommodation_cost or nightly_estimate(accommodation)
    budget = plan.budget.model_copy() if plan.budget else Budget()
    budget.total_attractions = round(sum(a.ticket_price for d in plan.days for a in d.attractions), 2)
    budget.total_hotels = round(sum(d.hotel.estimated_cost if d.hotel else d.accommodation_cost for d in plan.days), 2)
    budget.total_meals = round(sum(m.estimated_cost for d in plan.days for m in d.meals), 2)
    budget.total = round(budget.total_attractions + budget.total_hotels + budget.total_meals
        + budget.total_transportation + budget.total_inter_city_transport, 2)
    plan.budget = budget

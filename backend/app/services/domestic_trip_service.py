"""国内景点信息核验与只提示的时间检查，独立于 LLM。"""
import asyncio
import math
import re
from datetime import date, datetime, timedelta, timezone
from difflib import SequenceMatcher
from typing import Optional

import httpx

from ..models.schemas import Attraction, Budget, DayPlan, Location, OpeningHoursInfo, SourceReference, TripPlan, TripWarning
from ..planner.candidates import is_attraction_poi, normalize_poi_name
from ..planner.geo_verify import plan_mode, verify_day_locations
from .amap_service import AmapService
from .geo import haversine_meters, is_domestic
from .opening_hours import opening_warning, opening_windows

CHINA_TZ = timezone(timedelta(hours=8))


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
        return self.poi_cache[cache_key]

    async def lookup_hotel(self, name: str, city: str) -> Optional[Location]:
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


def _clock(minutes: int) -> str:
    days, minute = divmod(minutes, 1440)
    return f"{'次日 ' if days == 1 else f'+{days}天 ' if days else ''}{minute // 60:02d}:{minute % 60:02d}"


async def _fill_hotel_location(day: DayPlan, city: str, maps: DomesticMapClient) -> None:
    hotel = day.hotel
    if not hotel or not hotel.name.strip():
        return
    if hotel.location and is_domestic(hotel.location.longitude, hotel.location.latitude):
        return
    try:
        location = await maps.lookup_hotel(hotel.name.strip(), city)
    except Exception:
        # 酒店坐标仅用于展示，查询失败不影响时间检查。
        return
    if location is not None:
        hotel.location = location


async def check_day(day: DayPlan, city: str, maps: DomesticMapClient) -> DayPlan:
    """先纠偏，再查询营业时间与路程，保留原景点顺序。"""
    checked = day.model_copy(deep=True)
    checked.warnings = [w for w in checked.warnings if w.code == "location_outlier"]
    await verify_day_locations(checked, getattr(maps, "amap", maps),
                               route_mode=getattr(maps, "route_mode", None), fallback_city=city)
    flagged = {w.attraction_index for w in checked.warnings}
    checked.schedule_checked_at = china_now()
    checked.schedule_stale = False
    visit_date = date.fromisoformat(checked.date)
    pois, _ = await asyncio.gather(
        asyncio.gather(*(maps.lookup(a, city) if i not in flagged else asyncio.sleep(0, result=None)
                         for i, a in enumerate(checked.attractions)), return_exceptions=True),
        _fill_hotel_location(checked, city, maps),
    )
    if not checked.attractions:
        return checked
    # A national fallback may return a unique namesake far away. Never attach
    # its ID, hours or travel legs to a different position on the draft map.
    pois = [match_poi(stop, [poi]) if isinstance(poi, dict) else None
            for stop, poi in zip(checked.attractions, pois)]
    routes = await asyncio.gather(*(
        maps.travel(pois[i - 1]["location"], pois[i]["location"], city, checked.transportation)
        if pois[i - 1] and pois[i] else asyncio.sleep(0, result=None)
        for i in range(1, len(pois))
    ))
    cursor: Optional[int] = int(checked.start_time[:2]) * 60 + int(checked.start_time[3:])
    for index, (attraction, poi) in enumerate(zip(checked.attractions, pois)):
        hours = OpeningHoursInfo(fetched_at=checked.schedule_checked_at)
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
        attraction.opening_hours = hours
        attraction.travel_minutes = routes[index - 1] if index else None
        attraction.travel_source = "amap" if attraction.travel_minutes is not None else "unknown"
        if index:
            if attraction.travel_minutes is None:
                cursor = None
                checked.warnings.append(TripWarning(
                    code="travel_unknown", attraction_index=index, severity="info",
                    message=f"前往{attraction.name}的交通耗时待核实，此处及后续到达时间暂不估算。",
                ))
            elif cursor is not None:
                cursor += attraction.travel_minutes
            if attraction.travel_minutes is not None and attraction.travel_minutes > 90:
                checked.warnings.append(TripWarning(code="long_transfer", attraction_index=index,
                    message=f"前往{attraction.name}的地图交通估时约 {attraction.travel_minutes} 分钟，路程较长。"))
        duration = max(1, min(int(attraction.visit_duration), 1440))
        attraction.estimated_arrival = _clock(cursor) if cursor is not None else None
        departure = cursor + duration if cursor is not None else None
        attraction.estimated_departure = _clock(departure) if departure is not None else None
        windows = opening_windows(hours.weekly_text, hours.today_text, visit_date,
            datetime.fromisoformat(hours.fetched_at).astimezone(CHINA_TZ).date())
        if cursor is not None and departure is not None:
            code, detail = opening_warning(windows, cursor, departure)
        elif windows == []:
            code, detail = "closed_day", "按查询到的开放时间，当天可能闭馆，请核实或调整日期。"
        elif windows is None:
            code, detail = "hours_unknown", "开放时间待核实，请以景区官方公告及预约页面为准。"
        else:
            code, detail = "arrival_unknown", "已查询开放时间，但到达时间未知，暂无法检查入场时段。"
        if code:
            checked.warnings.append(TripWarning(code=code, attraction_index=index,
                severity="info" if code.endswith("unknown") else "warning", message=f"{attraction.name}：{detail}"))
        cursor = departure
    total_minutes = sum(max(0, a.visit_duration) for a in checked.attractions) + sum(r or 0 for r in routes)
    if total_minutes > 600 or (cursor is not None and cursor > 21 * 60):
        checked.warnings.append(TripWarning(code="busy_day", message="当天游览和交通时间较长，建议预留休息时间或减少景点。"))
    checked.warnings.append(TripWarning(code="estimate_notice", severity="info",
        message="时间从首个景点到达时刻开始估算，未计入用餐、排队及休息；开放时间仅供参考，停止入场时间与节假日变更请以官方公告为准。"))
    return checked


async def check_plan(plan: TripPlan, day_index: Optional[int] = None) -> TripPlan:
    result = plan.model_copy(deep=True)
    async with DomesticMapClient() as maps:
        maps.route_mode = plan_mode(plan)
        indices = [day_index] if day_index is not None else list(range(len(result.days)))
        # 小批量处理，避免长行程一次发出大量请求。
        for offset in range(0, len(indices), 3):
            batch = indices[offset:offset + 3]
            days = await asyncio.gather(*(check_day(result.days[i], result.days[i].city or result.city, maps) for i in batch))
            for index, day in zip(batch, days):
                result.days[index] = day
    return result


def recalculate_budget(plan: TripPlan) -> None:
    budget = plan.budget.model_copy() if plan.budget else Budget()
    budget.total_attractions = round(sum(a.ticket_price for d in plan.days for a in d.attractions), 2)
    budget.total_hotels = round(sum(d.hotel.estimated_cost if d.hotel else d.accommodation_cost for d in plan.days), 2)
    budget.total_meals = round(sum(m.estimated_cost for d in plan.days for m in d.meals), 2)
    budget.total = round(budget.total_attractions + budget.total_hotels + budget.total_meals
        + budget.total_transportation + budget.total_inter_city_transport, 2)
    plan.budget = budget

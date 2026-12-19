"""高德 Web 服务。失败时返回空结果，不记录带有密钥的 URL 或响应。"""

import asyncio
import logging
import math
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx
from loguru import logger

from ..config import get_settings
from ..models.schemas import Location, POIInfo, WeatherInfo

# 复用根证书，HTTP 连接仍由各自事件循环内的客户端管理。
_TLS = httpx.create_ssl_context(trust_env=False)


def _redact_amap_url(record: logging.LogRecord) -> bool:
    # httpx 在 INFO 级别自动记录请求 URL，包括查询参数中的 key。
    if isinstance(record.args, tuple):
        record.args = tuple(
            arg.copy_with(query=None) if isinstance(arg, httpx.URL) and arg.host == "restapi.amap.com" else arg
            for arg in record.args
        )
    return True


logging.getLogger("httpx").addFilter(_redact_amap_url)


def _sync(coro):
    """兼容同步调用者，包括在已有事件循环中调用的旧接口。"""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def _city(city: str) -> str:
    return city.rsplit("-", 1)[-1].strip()


def _location(value: str) -> Location | None:
    try:
        lon, lat = map(float, value.split(","))
        if -180 <= lon <= 180 and -90 <= lat <= 90:
            return Location(longitude=lon, latitude=lat)
    except (AttributeError, ValueError, TypeError):
        pass
    return None


def _rows(data: dict, key: str) -> list[dict]:
    rows = data.get(key) if isinstance(data, dict) else None
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def parse_place_pois(data: dict) -> list[POIInfo]:
    """Both v3 and v5 place/text return POIs, but only v5 nests business fields."""
    result = []
    for poi in _rows(data, "pois"):
        location = _location(poi.get("location"))
        if not location or not poi.get("name"):
            continue
        business = poi.get("business")
        tel = poi.get("tel") or (business.get("tel") if isinstance(business, dict) else None)
        result.append(POIInfo(
            id=str(poi.get("id") or ""), name=str(poi["name"]), location=location,
            type=str(poi.get("type") or ""), address=str(poi.get("address") or ""),
            tel=tel if isinstance(tel, str) else None,
            **{key: str(poi[key]) if isinstance(poi.get(key), (str, int)) else None
               for key in ("adcode", "typecode", "cityname", "adname", "pname")},
        ))
    return result


class AmapService:
    def __init__(self, api_key: str | None = None):
        self.api_key = (get_settings().vite_amap_web_key if api_key is None else api_key).strip()

    async def _get(self, path: str, **params) -> dict:
        if not self.api_key:
            return {}
        try:
            async with httpx.AsyncClient(timeout=10, trust_env=False, verify=_TLS) as client:
                response = await client.get(
                    f"https://restapi.amap.com/{path}", params={**params, "key": self.api_key}
                )
                response.raise_for_status()
                data = response.json()
            if isinstance(data, dict) and str(data.get("status")) == "1":
                return data
            code = data.get("infocode") if isinstance(data, dict) else ""
            logger.warning("AMap returned an error for {} infocode={}", path, code if str(code).isdigit() else "")
        except (httpx.HTTPError, ValueError, OSError) as exc:
            logger.warning("AMap request failed endpoint={} error={}", path, type(exc).__name__)
        return {}

    async def asearch_poi(self, keywords: str, city: str, citylimit: bool = True, limit: int = 10) -> list[POIInfo]:
        if limit < 1:
            return []
        data = await self._get(
            "v5/place/text", keywords=keywords, region=_city(city),
            city_limit=str(citylimit).lower(), page_size=min(limit, 25), show_fields="business",
        )
        return parse_place_pois(data)[:limit]

    async def aget_weather(self, city: str) -> list[WeatherInfo]:
        city = _city(city)
        data = await self._get("v3/weather/weatherInfo", city=city, extensions="all")
        forecasts = _rows(data, "forecasts")
        if not forecasts:
            return []
        result = []
        for cast in _rows(forecasts[0], "casts"):
            if not cast.get("date"):
                continue
            try:
                result.append(WeatherInfo(
                    date=cast["date"], city=city,
                    day_weather=cast.get("dayweather") or "", night_weather=cast.get("nightweather") or "",
                    day_temp=cast.get("daytemp"), night_temp=cast.get("nighttemp"),
                    wind_direction=cast.get("daywind") or "", wind_power=cast.get("daypower") or "",
                ))
            except ValueError:
                continue
        return result

    async def ageocode(self, address: str, city: str | None = None) -> Location | None:
        params = {"address": address}
        if city:
            params["city"] = _city(city)
        places = _rows(await self._get("v3/geocode/geo", **params), "geocodes")
        return _location(places[0].get("location")) if places else None

    async def aplan_route(
        self, origin_address: str, destination_address: str, origin_city: str | None = None,
        destination_city: str | None = None, route_type: str = "walking",
    ) -> dict[str, Any]:
        if route_type not in ("walking", "driving", "transit"):
            return {}
        origin, destination = await asyncio.gather(
            self.ageocode(origin_address, origin_city), self.ageocode(destination_address, destination_city)
        )
        if not origin or not destination:
            return {}
        return await self._route(origin, destination, route_type, origin_city, destination_city)

    async def aget_route_leg(self, origin: Location, destination: Location, mode: str = "driving") -> dict | None:
        """Coordinate-only route. Distance is in meters and duration in seconds."""
        if mode not in ("driving", "walking"):
            return None
        return await self._route(origin, destination, mode) or None

    async def _route(self, origin, destination, route_type, origin_city=None, destination_city=None):
        modes = {"walking": "步行", "driving": "驾车", "transit": "公交"}
        params = {
            "origin": f"{origin.longitude},{origin.latitude}",
            "destination": f"{destination.longitude},{destination.latitude}",
        }
        transit = route_type == "transit"
        if transit and (origin_city or destination_city):
            params["city"] = _city(origin_city or destination_city)
            params["cityd"] = _city(destination_city or origin_city)
        endpoint = "transit/integrated" if transit else route_type
        data = await self._get(f"v3/direction/{endpoint}", **params)
        routes = _rows(data.get("route"), "transits" if transit else "paths")
        if not routes:
            return {}
        try:
            distance = float(routes[0]["distance"])
            duration = int(routes[0]["duration"])
            if not math.isfinite(distance) or distance < 0 or duration < 0:
                return {}
        except (KeyError, TypeError, ValueError, OverflowError):
            return {}
        return {
            "distance": distance, "duration": duration, "route_type": route_type,
            "description": f"{modes[route_type]}约 {distance / 1000:.2f} 公里，预计 {math.ceil(duration / 60)} 分钟",
        }

    async def aget_poi_detail(self, poi_id: str) -> dict:
        data = await self._get("v5/place/detail", id=poi_id, show_fields="business,photos")
        pois = _rows(data, "pois")
        return pois[0] if pois else {}

    def search_poi(self, keywords: str, city: str, citylimit: bool = True, limit: int = 10) -> list[POIInfo]:
        return _sync(self.asearch_poi(keywords, city, citylimit, limit))

    def get_weather(self, city: str) -> list[WeatherInfo]:
        return _sync(self.aget_weather(city))

    def geocode(self, address: str, city: str | None = None) -> Location | None:
        return _sync(self.ageocode(address, city))

    def plan_route(self, origin_address: str, destination_address: str, origin_city: str | None = None,
                   destination_city: str | None = None, route_type: str = "walking") -> dict[str, Any]:
        return _sync(self.aplan_route(origin_address, destination_address, origin_city, destination_city, route_type))

    def get_poi_detail(self, poi_id: str) -> dict:
        return _sync(self.aget_poi_detail(poi_id))


_amap_service = None


def get_amap_service() -> AmapService:
    global _amap_service
    if _amap_service is None:
        _amap_service = AmapService()
    return _amap_service


def reset_amap_service() -> None:
    global _amap_service
    _amap_service = None

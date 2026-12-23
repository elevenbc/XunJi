"""Request-local candidate identity and POI role checks shared by collection and ingestion."""

import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Literal

from ..models.schemas import Location, POIInfo
from ..services.geo import haversine_meters, is_domestic
from ..storage.knowledge_repository import merge_sources, normalize_city

Role = Literal["attraction", "hotel", "meal", "hub", "other"]
_SERVICE = re.compile(r"高速服务区|服务区(?:$|[（(])|停车场|停车库|加油站|充电站|收费站|售票处|售票点|游客中心|游客服务中心|卫生间|派出所|政府|公司|医院|银行|营业厅|管理处")
_HOTEL = re.compile(r"酒店|宾馆|旅馆|旅舍|客栈|民宿|公寓|招待所|山庄.*(?:座|栋|楼|号房)|度假村.*[A-Z\d]座", re.I)
_SHOP = re.compile(r"购物|商场|商城|百货|超市|商业广场|专卖店|便利店")
_SCENIC = re.compile(r"步行街|风情街|古镇|古城|滑雪场|滑雪度假区|公园|博物馆|博物院|景区|旅游区|风景区")
_SUFFIX = re.compile(r"(?:国家地质公园|(?:国家级?)?风景名胜区|风景区|旅游景区|旅游区|景区)$")


def normalize_poi_name(value: str) -> str:
    text = re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", value).casefold())
    base = _SUFFIX.sub("", text)
    return base if len(base) >= 2 else text


def classify_poi_role(name: str | POIInfo, poi_type: str = "", typecode: str | None = None, *,
                      allow_shopping: bool = False) -> Role:
    if isinstance(name, POIInfo):
        name, poi_type, typecode = name.name, name.type, name.typecode
    name = re.sub(r"\s+", "", name)
    code = (typecode or "")[:2]
    if not name or _SERVICE.search(name):
        return "other"
    if _HOTEL.search(name):
        return "hotel"
    if _SHOP.search(name) and not name.endswith(("步行街", "风情街", "博物馆")):
        return "attraction" if allow_shopping else "other"
    if re.search(r"机场$|火车站$|高铁站$|客运站$|航站楼$|站[东西南北]广场$|站进站口$|站出站口$", name):
        return "hub"
    if code == "05" or re.search(r"餐厅|饭馆|餐馆|小吃店", name):
        return "meal"
    if _SCENIC.search(name):
        return "attraction"
    if code == "10" or re.search(r"住宿|酒店|宾馆", poi_type):
        return "hotel"
    if "餐饮" in poi_type:
        return "meal"
    if code == "06" or _SHOP.search(poi_type):
        return "attraction" if allow_shopping else "other"
    if code in {"01", "02", "03", "04", "07", "09", "12", "13", "15", "16", "17", "19", "20"} or re.search(
        r"交通设施|政府机构|政府机关|公司企业|金融保险|医疗保健|商务住宅|生活服务", poi_type
    ) or _SERVICE.search(poi_type):
        return "other"
    return "attraction"


def is_attraction_poi(name: str | POIInfo, poi_type: str = "", typecode: str | None = None, *,
                      allow_shopping: bool = False) -> bool:
    return classify_poi_role(name, poi_type, typecode, allow_shopping=allow_shopping) == "attraction"


@dataclass
class POICandidate:
    name: str
    region: str
    role: Role = "attraction"
    location: Location | None = None
    poi_id: str = ""
    sources: list[dict] = field(default_factory=list)
    aliases: list[str] = field(default_factory=list)
    candidate_id: str = ""
    name_zh: str = ""
    cityname: str = ""
    address: str = ""
    zones: list[str] = field(default_factory=list)
    meal_types: list[str] = field(default_factory=list)
    channels: list[str] = field(default_factory=list)
    experience: str = ""


class CandidateRegistry:
    """Keep short IDs stable in registration order. Ambiguous aliases are never guessed."""

    def __init__(self, *, allow_shopping=False):
        self.allow_shopping = allow_shopping
        self.by_id: dict[str, POICandidate] = {}
        self._aliases = defaultdict(list)
        self._amap_ids: dict[tuple[Role, str], POICandidate] = {}
        self._counts = defaultdict(int)

    def register(self, item: POICandidate) -> POICandidate | None:
        if item.role == "other" or (item.role == "attraction" and not is_attraction_poi(
            item.name, allow_shopping=self.allow_shopping
        )):
            return None
        if item.location and not is_domestic(item.location.longitude, item.location.latitude):
            item.location = None
        names = _names(item)
        matches = self._aliases[item.role, normalize_poi_name(item.name)]
        same = [c for c in matches if normalize_city(c.region) == normalize_city(item.region)
                and not (item.poi_id and c.poi_id and item.poi_id != c.poi_id)]
        existing = self._amap_ids.get((item.role, item.poi_id))
        if not existing and len(same) == 1:
            existing = same[0]
        if not existing and item.location and item.role == "attraction":
            # Province guides and local searches may index the same site under different regions.
            nearby = [c for c in matches if c.location and not (item.poi_id and c.poi_id)
                      and haversine_meters((item.location.longitude, item.location.latitude),
                                           (c.location.longitude, c.location.latitude)) <= 500]
            if len(nearby) == 1 and (item.poi_id or nearby[0].poi_id):
                existing = nearby[0]
        if existing:
            existing.cityname = item.cityname or existing.cityname
            if item.address and (item.poi_id or not existing.address):
                existing.address = item.address
            existing.zones = list(dict.fromkeys(existing.zones + item.zones))
            existing.meal_types = list(dict.fromkeys(existing.meal_types + item.meal_types))
            existing.channels = list(dict.fromkeys(existing.channels + item.channels))
            existing.experience = existing.experience or item.experience
            existing.sources = merge_sources(existing.sources, item.sources)
            if item.poi_id and not existing.poi_id:
                existing.aliases = _names(existing)
                existing.name = item.name
                existing.name_zh = item.name_zh or item.name
            if item.location and (item.poi_id or not existing.location):
                existing.location = item.location
            existing.poi_id = item.poi_id or existing.poi_id
            existing.aliases = list(dict.fromkeys([*existing.aliases, *names]))
            item = existing
        else:
            prefix = {"attraction": "P", "hotel": "H", "meal": "M", "hub": "T"}[item.role]
            self._counts[prefix] += 1
            item.candidate_id = f"{prefix}{self._counts[prefix]:03}"
            self.by_id[item.candidate_id] = item
        if item.poi_id:
            self._amap_ids[item.role, item.poi_id] = item
        for name in names:
            bucket = self._aliases[item.role, normalize_poi_name(name)]
            if item not in bucket:
                bucket.append(item)
        return item

    def register_evidence(self, region: str, name: str, data: dict):
        location = data.get("location")
        return self.register(POICandidate(
            name=name, name_zh=data.get("name_zh", name), region=region, role=data.get("role", "attraction"),
            cityname=data.get("cityname") or "", poi_id=data.get("poi_id", ""),
            address=data.get("address") or "", zones=data.get("zones", []), meal_types=data.get("meal_types", []),
            sources=data.get("sources", []), aliases=data.get("aliases", []),
            channels=data.get("channels", []), experience=data.get("experience", ""),
            location=Location.model_validate(location) if location else None,
        ))

    def identify(self, stop, city):
        if stop.poi_id:
            return self._amap_ids.get(("attraction", stop.poi_id))
        return self.match(stop.name_zh or stop.name, city, cross_region=True)

    def match(self, name: str, region: str, *, role: Role = "attraction", cross_region=False) -> POICandidate | None:
        key = normalize_poi_name(name)
        matches = self._aliases.get((role, key), [])
        city = normalize_city(region)
        local = [c for c in matches if c.cityname and normalize_city(c.cityname) == city]
        if not local:
            local = [c for c in matches if normalize_city(c.region) == city]
        choices = local or (matches if cross_region and key not in {"公园", "博物馆", "景区", "古镇"} else [])
        exact = [c for c in choices if name in _names(c)]
        choices = exact or choices
        return choices[0] if len(choices) == 1 else None


def _names(item: POICandidate) -> list[str]:
    return list(dict.fromkeys(filter(None, [item.name, item.name_zh, *item.aliases])))


def amap_evidence(hit: POIInfo, now: str) -> dict:
    source = {"kind": "amap", "title": f"高德地图 · {hit.name}", "fetched_at": now,
              "url": f"https://www.amap.com/detail/{hit.id}" if hit.id else ""}
    return {"name_zh": hit.name, "poi_id": hit.id, "cityname": hit.cityname,
            "address": hit.address, "sources": [source], "location": hit.location.model_dump()}

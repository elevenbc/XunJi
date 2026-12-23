"""Resolve a trip boundary independently of its display label and route duration."""
import re

from ..models.schemas import Location, RouteEndpoint
from .geo import haversine_meters, is_domestic

_TRANSPORT = re.compile(r"机场|航站楼|站$|站[东西南北]广场$|站[进出]站口$|火车站|高铁站|枢纽|取车|还车|码头|停车场")
_STAY = re.compile(r"酒店|宾馆|旅馆|民宿|住宿|夜宿|客栈")
_CHOICE = re.compile(r"[/／或、→]|待定|按实际|二选一")
_GENERIC = re.compile(r"^(?:抵达|出发|返程|到达|交通|出入|综合|公共|市内|市区)*(?:枢纽|机场|车站|火车站|高铁站|码头|停车场|站|起点|终点)$")


def coordinates(point):
    if point and is_domestic(point.longitude, point.latitude):
        return f"{point.longitude},{point.latitude}"


def _compact(name):
    return re.sub(r"[\s·、—-]", "", name or "")


def _stay_matches(label, hotel, zone, city):
    # Check the area before accepting a generic stay. A different hotel name is binding.
    area = re.sub(r"(?:周边|附近|一带|片区|市区|经济型|住宿|夜宿|入住)*(?:酒店|宾馆|旅馆|民宿|住宿点|住宿区|住宿地|客栈)(?:片区)?$",
                  "", _compact(label))
    if not area:
        return True
    if area == _compact(city) or area == _compact(city).removesuffix("市"):
        return True
    return len(area) >= 2 and any(area in _compact(s) for s in (hotel.name, hotel.address, zone))


def _stay_areas_match(label, hotel, zone):
    # A list of areas may describe one selected stay. A list of hotels cannot.
    areas = re.sub(r"(?:附近|周边|一带|片区|住宿区?|住宿点|夜宿|酒店|民宿)+$", "", label)
    parts = [_compact(p) for p in re.split(r"[/／或、]", areas)]
    sources = [_compact(s) for s in (zone, hotel.address, hotel.name)]
    return all(len(p) >= 2 and not _STAY.search(p) and not _TRANSPORT.search(p)
               and any(p in source for source in sources) for p in parts)


def select_endpoint(name, city, hotel, zone, *, required=False):
    """Return a local decision and optionally a concrete name to look up."""
    name = (name or "").strip()
    ep = RouteEndpoint(display_name=name, role="place", status="pending")
    label = re.sub(r"（[^）]*）|\([^)]*\)", "", name).strip()
    if not name and not hotel:
        if not required:
            return RouteEndpoint(travel_status="not_required"), ""
        ep.reason = "missing"
        return ep, ""
    hub = bool(_TRANSPORT.search(label))
    stay_advice = hotel and _STAY.search(label) and not hub and "建议" in name
    ambiguous = _CHOICE.search(label) or (_CHOICE.search(name) and not stay_advice)
    # A selected overnight hotel disambiguates the itinerary's own overnight zone.
    uncertain = re.search(r"待定|按实际|二选一|→", name)
    multiple_hotels = len(re.findall(r"酒店|宾馆|旅馆|民宿|客栈|公寓", label)) > 1 and ambiguous
    if uncertain or multiple_hotels:
        ep.role = "hub" if hub else "place"
        ep.reason = "choose_endpoint"
        return ep, ""
    if hotel and (not name or name == hotel.name or (name == zone and not hub)
                  or (not hub and _STAY.search(label) and _stay_areas_match(label, hotel, zone))):
        stay = True
    elif ambiguous or re.search(r"取车点|还车点|出发地|入住点", label):
        ep.role = "hub" if hub else "place"
        ep.reason = "choose_endpoint"
        return ep, ""
    else:
        stay = bool(not hub and _STAY.search(name))
        if stay and hotel and not _stay_matches(label, hotel, zone, city):
            ep.role, ep.status, ep.reason = "hotel", "conflict", "different_hotel"
            return ep, ""
    if stay:
        ep.role = "hotel"
        if hotel and coordinates(hotel.location):
            ep.poi_name, ep.poi_id, ep.location = hotel.name, hotel.poi_id or "", hotel.location
            ep.status, ep.reason = "verified", "selected_hotel"
        else:
            ep.reason = "missing_hotel"
        return ep, ""
    ep.role = "hub" if hub else "place"
    short = label.removeprefix((city or "").removesuffix("市")).removeprefix("市")
    if (not label or not short or (_GENERIC.fullmatch(short) and not (short == "站" and label != short)) or
            re.search(r"(?:市区|片区|一带|周边|附近|自治区|自治州|区|县|市|省)$", label)
            and not label.endswith(("景区", "园区", "夜市", "街区"))):
        ep.reason = "choose_endpoint"
        return ep, ""
    ep.reason = "lookup"
    return ep, label


def _within(row, point, radius):
    try:
        xy = tuple(map(float, row["location"].split(",")))
        return (len(xy) == 2 and is_domestic(*xy)
                and haversine_meters(xy, tuple(map(float, point.split(",")))) <= radius)
    except (ValueError, TypeError, AttributeError, KeyError):
        return False


def same_place_id(rows, name, city, point=None, visit_id=None, visit_point=None):
    """A nearby generic toponym may duplicate a scenic record. Never collapse two real sites."""
    matches = [r for r in rows if isinstance(r, dict) and r.get("id") and r.get("name") == name
               and (not r.get("cityname") or not city or city.removesuffix("市") in
                    {s.removesuffix("市") for s in (r.get("cityname"), r.get("adname")) if isinstance(s, str)})]
    if not matches or _TRANSPORT.search(name):
        return None
    if len(matches) == 1:
        return matches[0]["id"]
    if visit_id and visit_point:
        target = [r for r in matches if r["id"] == visit_id and str(r.get("typecode")).startswith("11")]
        if (len(target) == 1 and _within(target[0], visit_point, 30)
                and (not point or _within(target[0], point, 40))
                and all(r.get("typecode") == "190700" and _within(r, visit_point, 40)
                        and r.get("adname") and r["adname"] == target[0].get("adname")
                        for r in matches if r["id"] != visit_id)):
            return visit_id
    exact = [r for r in matches if point and _within(r, point, 1)]
    return exact[0]["id"] if len(exact) == 1 else None


def map_candidates(rows, label, city):
    """Only a unique exact transport POI may resolve a named station or terminal."""
    candidates = {}
    for row in rows:
        if not isinstance(row, dict) or not row.get("id") or not isinstance(row.get("name"), str):
            continue
        try:
            lon, lat = map(float, row["location"].split(","))
        except (KeyError, ValueError, AttributeError):
            continue
        if not is_domestic(lon, lat):
            continue
        plaza = (row["name"] == label and re.search("站[东西南北]广场$", label)
                 and row.get("typecode") == "110105")
        if row.get("typecode") and not str(row["typecode"]).startswith("15") and not plaza:
            continue
        if not _TRANSPORT.search(row["name"]):
            continue
        region = row.get("cityname")
        areas = {s.removesuffix("市") for s in (region, row.get("adname")) if isinstance(s, str)}
        if areas and city and city.removesuffix("市") not in areas:
            continue
        candidates[row["id"]] = (row["name"], Location(longitude=lon, latitude=lat))
    names = list(dict.fromkeys(x[0] for x in candidates.values()))
    exact = [(key, loc) for key, (n, loc) in candidates.items() if n == label]
    if len(exact) == 1 and not label.endswith("枢纽"):
        return *exact[0], []
    return "", None, names[:5]


async def resolve_endpoint(name, city, hotel, zone, maps, *, required=False, source="legacy"):
    if source == "visits":
        return RouteEndpoint(reason="outside_scope", travel_status="not_required")
    if source == "pending":
        hint, query = select_endpoint(name, city, None, "", required=True)
        candidates = []
        if query and hint.role == "hub" and hasattr(maps, "transport_poi"):
            try:
                key, _, options = await maps.transport_poi(query, city)
                candidates = [query] if key else options
            except Exception:
                pass
        elif query:
            candidates = [query]
        return RouteEndpoint(status="pending", role=hint.role, reason="unconfirmed",
                             display_name="待指定", candidates=candidates)
    ep, lookup = select_endpoint(name, city, hotel, zone, required=required)
    if (source in {"form", "edited", "notes"} and ep.role == "hotel"
            and ep.reason in {"missing_hotel", "different_hotel"} and hasattr(maps, "named_hotel")):
        try:
            key, loc = await maps.named_hotel(name, city)
        except Exception:
            key, loc = None, None
        if key and coordinates(loc):
            return RouteEndpoint(role="hotel", display_name=name, poi_name=name, poi_id=key,
                                 location=loc, status="verified", reason="named_hotel")
    if not lookup:
        return ep
    try:
        if ep.role == "hub" and hasattr(maps, "transport_poi"):
            ep.poi_id, point, ep.candidates = await maps.transport_poi(lookup, city)
        elif not lookup.endswith("枢纽"):
            point = await maps.anchor(lookup, city)
        else:
            point = None
    except Exception:
        point = None
    if coordinates(point):
        ep.location, ep.poi_name, ep.status, ep.reason = point, lookup, "verified", "map"
    else:
        ep.reason = "choose_hub" if ep.candidates else "unlocated"
    return ep


def suspicious_duration(minutes, meters, mode, local):
    if minutes is None:
        return False
    if minutes < 0 or (minutes == 0 and meters > 100):
        return True
    if local and meters < 80_000 and minutes > 480:
        return True
    return mode == "自驾" and meters > 5000 and meters > (minutes + 1) * 3000

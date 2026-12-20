"""Offline stage fixtures. Distances and times simulate API responses, not road advice."""

import asyncio
import json
from contextlib import nullcontext
from unittest.mock import patch

from app.models.schemas import Location, POIInfo, TripPlan, WeatherInfo
from app.planner.pipeline import DomesticTripPlanner
from app.services.llm_service import LLMResponse
from .scenarios import HUB


POINTS = {
    HUB: (87.47, 43.91), "乌鲁木齐": (87.62, 43.82), "布尔津": (86.86, 47.70),
    "禾木": (87.44, 48.57), "贾登峪": (87.13, 48.50), "克拉玛依": (84.88, 45.58),
    "博乐": (82.06, 44.90), "喀纳斯": (87.04, 48.80), "赛里木湖": (81.18, 44.60),
    "白哈巴": (86.78, 48.69), "北京南站": (116.38, 39.86), "东城": (116.4, 39.93),
    "将军山": (88.15, 47.88), "市区": (87.62, 43.82), "机场": (87.47, 43.91),
}
# Directed driving fixtures (minutes, kilometres).
LEGS = {
    (HUB, "乌鲁木齐"): (45, 24), ("乌鲁木齐", "布尔津"): (455, 635),
    ("布尔津", "禾木"): (200, 165), ("禾木", "贾登峪"): (145, 90),
    ("贾登峪", "布尔津"): (170, 135), ("布尔津", "克拉玛依"): (255, 320),
    ("克拉玛依", "博乐"): (300, 380), ("博乐", "乌鲁木齐"): (375, 520),
    ("乌鲁木齐", HUB): (50, 25), (HUB, "喀纳斯"): (630, 780), ("喀纳斯", "赛里木湖"): (690, 850),
}


class StagedMaps:
    def __init__(self, case):
        self.case = case
        self.stops = {s.name: s for day in case.days for s in day}
        self.searches, self.edges, self.weather = [], [], []
        self.active = self.peak = 0

    async def ageocode(self, name, city):
        if name in POINTS:
            lon, lat = POINTS[name]
            return Location(longitude=lon, latitude=lat)

    async def anchor(self, name, city):
        return await self.ageocode(name, city)

    async def lookup(self, stop, city):
        return {"id": stop.poi_id, "name": stop.name,
                "location": f"{stop.location.longitude},{stop.location.latitude}",
                "business": {"opentime_week": self.stops[stop.name].hours}}

    async def travel(self, origin, destination, city, transportation):
        def key(point):
            coords = tuple(map(float, point.split(",")))
            return next((k for k, v in POINTS.items() if v == coords), "")
        return LEGS.get((key(origin), key(destination)), (20, 0))[0]

    async def aget_route_leg(self, origin, destination, mode):
        def key(loc):
            return next((k for k, v in POINTS.items() if v == (loc.longitude, loc.latitude)), "")
        pair = key(origin), key(destination)
        self.edges.append(pair)
        if pair in LEGS:
            minutes, km = LEGS[pair]
            return dict(duration=minutes*60, distance=km*1000)

    async def aget_weather(self, city):
        self.weather.append(city)
        return [WeatherInfo(city=city.removesuffix("地区"), date=self.case.date_at(i), day_weather="小雪")
                for i in range(min(len(self.case.days), 4))]

    async def asearch_poi(self, keywords, city, limit, **kwargs):
        self.searches.append((keywords, city, limit))
        self.active += 1
        self.peak = max(self.peak, self.active)
        await asyncio.sleep(0)
        self.active -= 1
        zone = keywords.split()[0]
        lon, lat = POINTS.get(zone, POINTS["乌鲁木齐"] if self.case.city == "新疆" else POINTS["东城"])

        def poi(name, role="景点", location=None):
            return POIInfo(id="map-" + name, name=name, address=zone + "路", type=role,
                           location=location or Location(longitude=lon, latitude=lat))

        if "酒店" in keywords:
            if zone not in POINTS:
                return []
            return [poi(zone + f"酒店{i}", "酒店") for i in range(4)]
        if "餐厅" in keywords:
            if zone not in POINTS:
                return []
            return [poi(zone + keywords.split()[1] + "餐厅", "餐饮服务")]
        if keywords == HUB:
            return [poi(HUB, "机场")]
        hit = next((s for s in self.stops.values() if keywords in s.name), None)
        junk = [poi("购物商场"), poi("景区停车场"), poi("酒店A座")]
        return ([poi(hit.name, location=hit.location)] if hit else []) + junk


class StagedModel:
    def __init__(self, case):
        self.case = case
        self.prompts = []
        self.ids = {}

    async def ainvoke(self, messages, **kwargs):
        case = self.case
        prompt = messages[-1]["content"]
        self.prompts.append(prompt)
        if len(self.prompts) == 1:
            payload = {"days": [
                dict(day_index=i, date=case.date_at(i), city=city, zone=zone, overnight_zone=base,
                     day_type=kind, driving_minutes_est=1, sub_attraction_queries=[s.name for s in case.days[i]])
                for i, (city, zone, base, kind) in enumerate(case.itinerary)
            ]}
        elif len(self.prompts) == 2:
            context = json.loads(prompt)
            self.ids = {row[1]: row[0] for row in context["candidates"]}
            rows = []
            for i, day in enumerate(context["skeleton"]["days"]):
                stops = case.days[0 if case.duplicate else i]
                base = day["overnight_zone"]
                slots = [("lunch", day["zone"], "午餐")]
                if base:
                    slots.append(("dinner", base, "晚餐"))
                if i:
                    slots.append(("breakfast", day["start_anchor"], "早餐"))
                rows.append(dict(day_index=i, description=day["zone"], hotel_id=self.ids.get(base+"酒店0"),
                                 stops=[dict(candidate_id=self.ids[s.name], visit_duration=s.minutes) for s in stops],
                                 meals=[dict(type=slot, candidate_id=self.ids.get(zone+word+"餐厅"), estimated_cost=20)
                                        for slot, zone, word in slots]))
            payload = {"days": rows, "overall_suggestions": "预留交通时间。"}
        else:
            payload = {"patches": [dict(day_index=1, operation="replace_stop", old_name_or_id=self.ids["故宫博物院"],
                                       new_candidate_id=self.ids["景山公园"], reason_code="DUPLICATE_STOP")]}
        return LLMResponse(json.dumps(payload, ensure_ascii=False), 30, 20, 50, 1)


async def run_staged(case, repository):
    maps, model = StagedMaps(case), StagedModel(case)
    if case.snow:
        repository.save_ingestion(case.city, [], [
            dict(city=case.city, name=name, longitude=x, latitude=y)
            for name, x, y in [("将军山滑雪场", 88.15, 47.88), ("远方博物馆", 81.18, 44.6)]
        ], [("将军山滑雪场", "远方博物馆", "same-note")])
    if case.city == "新疆":
        for place in ("新疆", "喀纳斯", "阿勒泰地区"):
            repository.save_ingestion(place, [], [dict(city=place, name=place+"观景台")], [])
        repository.save_ingestion("新疆", [], [
            dict(city="新疆", name="喀纳斯月亮湾", longitude=87.05, latitude=48.66,
                 sources=[dict(kind="note", title="喀纳斯冬季攻略", url="fixture://moon", fetched_at="2026-12-01")]),
        ], [])
    planner = DomesticTripPlanner(model, maps, repository, verification_factory=lambda: nullcontext(maps))
    with patch("app.services.xhs_service.search_xhs_attractions", return_value="攻略建议留足转场时间"):
        plan = await planner.plan_trip(case.request())
    return plan, planner.last_metrics, model, maps


async def evaluate_staged(case, repository):
    plan, metrics, model, maps = await run_staged(case, repository)
    calls = len(model.prompts)
    stops = [a for d in plan.days for a in d.attractions]
    grounded = [*stops, *(d.hotel for d in plan.days if d.hotel), *(m for d in plan.days for m in d.meals)]
    checks = {
        "final_check": all(d.timeline and not d.schedule_stale for d in plan.days)
                       and metrics.review_stop not in {"deadline", "unavailable"},
        "json_valid": TripPlan.model_validate_json(plan.model_dump_json()) == plan,
        "itinerary": [(d.city, d.zone, d.overnight_zone, sorted(a.name for a in d.attractions)) for d in plan.days]
                     == [(*itinerary[:3], sorted(s.name for s in day)) for itinerary, day in zip(case.itinerary, case.days)],
        "evidence_grounded": all(a.sources and a.location and a.poi_id == "map-"+a.name
                                 and any(s.url.endswith(a.poi_id) for s in a.sources) for a in grounded),
        "stages": calls == (3 if case.duplicate else 2) and metrics.skeleton_days == len(case.days)
                  and metrics.total_tokens == 50*calls and metrics.violations_after == 0 and maps.peak <= 6,
        "filtered": not any(word in model.prompts[1] for word in ("停车场", "酒店A座", "购物商场")),
    }
    if case.city == "新疆":
        hotel_queries = [term for term, _, _ in maps.searches if "酒店" in term]
        checks.update(
            sparse_route='"minutes": 630' in model.prompts[0] and metrics.verified_legs == 9
                         and "455分钟" in plan.days[1].transfer_info and 9 <= len(maps.edges) <= 15,
            overnight=len(hotel_queries) == len(set(hotel_queries)) == 6 and not plan.days[-1].hotel
                      and all(d.hotel and d.hotel.name.startswith(d.overnight_zone) for d in plan.days[:-1]),
            food=all(m.name.startswith({"breakfast": d.start_anchor, "lunch": d.zone, "dinner": d.overnight_zone}[m.type])
                     for d in plan.days for m in d.meals),
            weather=len(plan.weather_info) == 4 and len(maps.weather) == 4 and "新疆" not in maps.weather,
            graph=all(metrics.graph_rag_hits.get(key) for key in ("新疆", "喀纳斯", "阿勒泰地区")),
            merged_sources=any(a.name == "喀纳斯月亮湾" and {s.kind for s in a.sources} == {"note", "amap"}
                               for a in stops),
        )
    if case.duplicate:
        checks["critic"] = metrics.critic_triggered and metrics.critic_fixes == 1 and metrics.violations_before == 1
    if case.snow:
        prompt = model.prompts[0]
        checks["snow_graph"] = ("候选景点：将军山滑雪场" in prompt and "室内" not in prompt
                                and "同篇攻略共现" in prompt and "高频顺路组合" not in prompt)
    return checks, plan, metrics

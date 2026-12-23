"""Join model-authored prose to verified candidates and the fixed itinerary."""

import re

from pydantic import BaseModel, Field, field_validator, model_validator

from ..models.schemas import Attraction, DayPlan, Hotel, Meal, TripPlan, TripRequest, WeatherInfo
from ..services.domestic_trip_service import nightly_estimate
from ..services.geo import is_domestic
from .candidates import CandidateRegistry, POICandidate
from .intent import PlanningBrief
from .skeleton import RouteSkeleton, normalize_text_list


class DraftStop(BaseModel):
    candidate_id: str | None = None
    name: str = ""
    visit_duration: int = Field(default=90, gt=0, le=1440)
    description: str = ""
    category: str | None = "景点"
    ticket_price: float = Field(default=0, ge=0, allow_inf_nan=False)
    reservation_required: bool | None = False
    reservation_tips: str | None = ""
    locked: bool = False


class DraftMeal(BaseModel):
    type: str
    candidate_id: str | None = None
    name: str = ""
    description: str | None = ""
    estimated_cost: float = Field(default=0, ge=0, allow_inf_nan=False)


class DraftDay(BaseModel):
    day_index: int
    description: str = ""
    transportation: str = ""
    accommodation: str = ""
    hotel_id: str | None = None
    hotel_name: str | None = None
    hotel_cost: float = Field(default=0, ge=0, allow_inf_nan=False)
    stops: list[DraftStop] = Field(default_factory=list, max_length=20)
    meals: list[DraftMeal] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def accept_full_day(cls, data):
        if isinstance(data, dict) and "attractions" in data:
            hotel = data.get("hotel") or {}
            if not isinstance(hotel, dict):
                raise ValueError("酒店字段应为对象")
            return {**data, "stops": data["attractions"], "hotel_name": hotel.get("name"),
                    "hotel_id": data.get("hotel_id") or hotel.get("candidate_id"),
                    "hotel_cost": hotel.get("estimated_cost", 0)}
        return data


class PlanDraft(BaseModel):
    days: list[DraftDay]
    tradeoffs: list[str] = Field(default_factory=list)
    overall_suggestions: str = ""

    @field_validator("tradeoffs", mode="before")
    @classmethod
    def normalize_tradeoffs(cls, value):
        return normalize_text_list(value)

    @field_validator("overall_suggestions", mode="before")
    @classmethod
    def normalize_suggestions(cls, value):
        if isinstance(value, list):
            return "\n".join(normalize_text_list(value))
        return "" if value is None else str(value)


def area_key(name: str) -> str:
    return re.sub(r"(?:地区|自治州|市|县|区)$", "", name.rsplit("-", 1)[-1].strip())


def in_area(item: POICandidate, zone: str, city: str) -> bool:
    if item.zones:
        return area_key(zone) in {area_key(z) for z in item.zones}
    return area_key(item.cityname or item.region) in {area_key(city), area_key(zone)}


def _fields(item):
    return dict(name=item.name, address=item.address, location=item.location.model_copy(),
                poi_id=item.poi_id, sources=item.sources)


def candidate_stop(item: POICandidate, stop: DraftStop | None = None) -> Attraction:
    details = stop or DraftStop(description=f"游览{item.name}，出发前核实开放时间和入场要求。")
    return Attraction(**_fields(item), name_zh=item.name_zh or item.name,
                      candidate_id=item.candidate_id, retrieval_channels=item.channels,
                      **details.model_dump(exclude={"candidate_id", "name"}))


def plan_weather(days, weather_by_city):
    by_date = {}
    for city, forecasts in weather_by_city.items():
        for raw in forecasts:
            forecast = WeatherInfo.model_validate(raw)
            place = forecast.city or city
            by_date[area_key(place), forecast.date] = forecast.model_copy(update={"city": place})
    return [by_date[key] for day in days if (key := (area_key(day.city), day.date)) in by_date]


def add_tradeoffs(plan, reasons):
    notes = list(dict.fromkeys(reason.strip() for reason in reasons if reason.strip()))
    plan.planning_brief = {**(plan.planning_brief or {}), "tradeoffs": notes}
    missing = [reason for reason in notes if reason not in plan.overall_suggestions]
    if missing:
        plan.overall_suggestions = "\n".join([*missing, plan.overall_suggestions]).strip()


def assemble_trip_plan(draft: PlanDraft | TripPlan | dict, request: TripRequest, brief: PlanningBrief,
                       skeleton: RouteSkeleton, registry: CandidateRegistry, weather_by_city: dict) -> TripPlan:
    if isinstance(draft, TripPlan):
        draft = draft.model_dump()
    draft = PlanDraft.model_validate(draft)
    drafts = {day.day_index: day for day in draft.days}
    if (len(draft.days) != request.travel_days or set(drafts) != set(range(request.travel_days))
            or len(skeleton.days) != request.travel_days):
        raise ValueError("PlanDraft JSON 天数不完整或编号重复")
    days = []
    notices = []

    def resolve(cid, name, role, city):
        item = registry.by_id.get(cid)
        if not item or item.role != role:
            item = registry.match(name or "", city, role=role, cross_region=True)
        if item and item.location and is_domestic(item.location.longitude, item.location.latitude):
            return item

    for sk in skeleton.days:
        d = drafts[sk.day_index]
        stops = []
        for stop in d.stops:
            item = resolve(stop.candidate_id, stop.name, "attraction", sk.city)
            if item:
                stops.append(candidate_stop(item, stop))
            else:
                notices.append(f"第{sk.day_index+1}天的景点{stop.name or stop.candidate_id or ''}未能核验，已略去。")

        hotel = None
        base = sk.overnight_zone or (sk.city if sk.day_index < request.travel_days-1 else "")
        if base:
            item = resolve(d.hotel_id, d.hotel_name, "hotel", base)
            if not item or not in_area(item, base, sk.city):
                item = next((c for c in registry.by_id.values() if c.role == "hotel" and c.location
                             and in_area(c, base, sk.city)), None)
            if item:
                selected = d.hotel_id == item.candidate_id or d.hotel_name == item.name
                # A replacement hotel cannot inherit the rejected candidate's quote.
                cost = d.hotel_cost if selected and d.hotel_cost else nightly_estimate(request.accommodation)
                hotel = Hotel(**_fields(item), estimated_cost=cost)
        meals = []
        for meal in d.meals:
            zone = {"breakfast": sk.start_anchor, "dinner": base}.get(meal.type) or sk.zone
            item = resolve(meal.candidate_id, meal.name, "meal", zone)
            if not item or not in_area(item, zone, sk.city) or (item.meal_types and meal.type not in item.meal_types):
                item = next((c for c in registry.by_id.values() if c.role == "meal" and c.location
                             and in_area(c, zone, sk.city) and meal.type in c.meal_types), None)
            fields = _fields(item) if item else {"name": f"{zone}当地餐饮"}
            meals.append(Meal(**fields, type=meal.type, description=meal.description, estimated_cost=meal.estimated_cost))
        transfer = sk.day_type in ("mixed", "transfer") or bool(days and days[-1].city != sk.city)
        info = ""
        if sk.driving_minutes_est or transfer:
            distance = (f"高德约{sk.verified_distance_km:g}公里" if sk.verified_distance_km is not None
                        else "路程待核实")
            minutes = f"，约{sk.driving_minutes_est}分钟" if sk.driving_minutes_est else ""
            mode = brief.travel_mode
            if sk.verified_distance_km is not None and mode not in ("自驾", "步行"):
                mode += "（以下为驾车参考）"
            target = base or sk.end_anchor
            info = f"{sk.start_anchor} → {target}，{mode}，{distance}{minutes}"
        days.append(DayPlan(**sk.model_dump(exclude={"driving_minutes_est", "verified_distance_km",
                                                    "focus_goals", "sub_attraction_queries"}),
                            description=d.description, transportation=d.transportation or brief.travel_mode,
                            accommodation=d.accommodation if base else "", hotel=hotel, attractions=stops,
                            meals=meals, is_transfer_day=transfer, transfer_info=info))
    plan = TripPlan(city=request.city, cities=list(dict.fromkeys(d.city for d in days)), days=days,
                    scope=brief.scope, route_mode=brief.route_mode, planning_brief=brief.model_dump(),
                    focus_notes=(request.free_text_input or "").strip(), start_date=request.start_date,
                    end_date=request.end_date, overall_suggestions=draft.overall_suggestions,
                    weather_info=plan_weather(days, weather_by_city), collection_notices=notices)
    add_tradeoffs(plan, [*skeleton.tradeoffs, *draft.tradeoffs])
    return plan

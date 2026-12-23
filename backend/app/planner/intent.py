"""Deterministic trip intent, with optional bounded extraction of additional named entities."""

import asyncio
import json
import re
from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

from ..models.schemas import TripRequest

_PROVINCES = set("""
河北 山西 辽宁 吉林 黑龙江 江苏 浙江 安徽 福建 江西 山东 河南 湖北 湖南 广东 海南 四川 贵州 云南 陕西 甘肃 青海 台湾
内蒙古 广西 西藏 宁夏 新疆 香港 澳门
""".split())
_REGIONS = set("""
东北 华北 华中 华南 华东 西北 西南 江南 川西 甘南 伊犁 北疆 南疆 青甘 甘青 青藏 川藏 滇西 滇西北
大西北 呼伦贝尔 河西走廊 长三角 珠三角 京津冀 云贵高原 川西高原
""".split())
_ACTIVITIES = "滑雪 徒步 露营 潜水 赏雪 温泉 摄影 骑行 观星 登山 漂流 购物".split()
_NEGATIVE = re.compile(r"不要|不想|不用|不需要|不考虑|别去|不去|不吃|避开|避免|少走|不安排|不参加|拒绝|不")
_PRIORITY = re.compile(r"重点|优先|必须|必去|一定要|为主|重头戏|核心")
_FILLER = re.compile(
    r"其中|包括|一定要|必须|必去|作为|重点|主要|希望|想要|优先|安排|多玩|深度|游览|游玩|偏向|最好|可以|一些|尽量|"
    r"我们|这次|喜欢|参观|打卡|体验|品尝|以及|还有|然后|[一二两三四五六七八九十半\d]+[天日晚]|"
    r"带父母|带孩子|带老人|出行|每天|点后出发|全程|自驾游?|驾车|租车|开车|大?环线|为主|为重|核心|"
    r"景点有|景点包括|包含|[春夏秋冬][季天]|旅游|旅行|路线|进行|同时|都要|计划|沿途|特别|两个|一下|一次|一回|[是的在去玩想要也请看吃逛]"
)
_HUB = r"[\u4e00-\u9fffA-Za-z0-9]{2,20}?"
_ENDPOINTS = (
    re.compile(rf"(?:以|从)?(?P<name>{_HUB})(?:作为|为|是|当作)?(?P<kind>起终点|起止点|起点和终点|往返|出发|起点|终点)"),
    re.compile(rf"(?P<kind>起终点|起止点|起点和终点|起点|终点|返回|回到)(?:均为|都是|为|是|在|到|[:：])?(?P<name>{_HUB})$"),
)


class PlanningBrief(BaseModel):
    scope: Literal["city", "province", "region"]
    route_mode: Literal["urban", "strict_stays", "regional_loop"]
    requested_destinations: list[str]
    origin_hub: str = ""
    destination_hub: str = ""
    priority_spots: list[str] = Field(default_factory=list)
    requested_spots: list[str] = Field(default_factory=list)
    activities: list[str] = Field(default_factory=list)
    exclusions: list[str] = Field(default_factory=list)
    travel_mode: str
    season: Literal["spring", "summer", "autumn", "winter"]
    guide_queries: list[str] = Field(default_factory=list)
    spot_queries: list[str] = Field(default_factory=list)


def destination_scope(city: str) -> str:
    name = re.sub(r"(?:维吾尔|壮族|回族)?自治区$|省$|特别行政区$", "", city.strip())
    name = name.removesuffix("大环线").removesuffix("环线")
    if name in _PROVINCES:
        return "province"
    if name in _REGIONS:
        return "region"
    # Municipalities stay in city mode unless explicitly requested otherwise.
    return "city"


def _unique(items):
    return list(dict.fromkeys(item for item in items if item))


def _terms(clause: str) -> list[str]:
    terms = _FILLER.sub(" ", clause)
    return [term for term in re.split(r"(?<=\w\w)[和与及](?=\w\w)|[\s、/+：:]+", terms)
            if 2 <= len(term) <= 20 and not term.isdigit()]


def _entities(text: str):
    priority, spots, exclusions, positive = [], [], [], []
    origin = destination = ""
    text = re.sub(r"\s*([和与及])\s*", r"\1", text)
    for clause in re.split(r"[,，。；;！!\n]|但是|不过|但", text):
        clause = clause.strip()
        if not clause:
            continue
        negative = _NEGATIVE.search(clause)
        if negative:
            excluded = clause[negative.end():]
            exclusions.extend(_terms(excluded))
            exclusions.extend(activity for activity in _ACTIVITIES if activity in excluded)
            if re.search(r"商场|逛街|购物", excluded):
                exclusions.append("购物")
            clause = clause[:negative.start()]
        positive.append(clause)
        # Recognize endpoints before splitting on conjunctions or removing filler words.
        for part in re.split(r"[、/+\s]+", clause):
            for pattern in _ENDPOINTS:
                match = pattern.search(part)
                if not match:
                    continue
                name, kind = match["name"], match["kind"]
                name = re.split(r"将在|将于|拟在|准备在|打算在|计划在|从|选择|希望|全程自驾|我们|以", name)[-1]
                if kind not in ("返回", "回到", "终点"):
                    origin = name
                if kind not in ("出发", "起点"):
                    destination = name
                part = part.replace(match[0], "")
                break
            for term in _terms(part):
                spots.append(term)
                if _PRIORITY.search(clause):
                    priority.append(term)
    return origin, destination, priority, spots, _unique(exclusions), " ".join(positive)


def extract_focus_terms(free_text: str) -> list[str]:
    _, _, priority, spots, _, _ = _entities(free_text or "")
    return _unique(priority + spots)[:4]


def _queries(brief: PlanningBrief) -> PlanningBrief:
    blocked = brief.exclusions

    def allowed(term):
        return term not in blocked and not any(word in term for word in blocked)

    brief.activities = [a for a in _unique(brief.activities) if allowed(a)]
    brief.priority_spots = [s for s in _unique(brief.priority_spots) if allowed(s)]
    brief.requested_spots = [s for s in _unique(brief.priority_spots + brief.requested_spots) if allowed(s)]
    brief.spot_queries = _unique([brief.origin_hub, brief.destination_hub, *brief.priority_spots,
                                  *brief.activities, *brief.requested_spots])
    season = {"winter": "冬季", "spring": "春季", "summer": "夏季", "autumn": "秋季"}[brief.season]
    theme = " ".join([season, brief.travel_mode, *brief.activities[:2]])
    brief.guide_queries = _unique([f"{theme} {' '.join(brief.priority_spots[:2])}".strip(),
                                   *(f"{spot} {season} {brief.travel_mode}" for spot in brief.priority_spots)])
    return brief


def build_rule_brief(request: TripRequest) -> PlanningBrief:
    places = [stay.city for stay in request.cities]
    origin, destination, priority, spots, exclusions, positive = _entities(request.free_text_input or "")
    if request.access.mode == "visits":
        origin = destination = ""
    else:
        origin = request.access.origin or origin
        destination = request.access.destination or destination
    driving = bool(re.search(r"自驾|驾车|开车|租车", positive + request.transportation))
    scope = request.scope
    if scope == "auto":
        scope = destination_scope(request.city)
        long_drive = driving and len(places) == 1 and (
            (origin and destination) or (request.travel_days >= 7 and len(priority) >= 2)
        )
        if scope == "city" and (request.route_mode == "regional_loop" or re.search(r"环线|环游", positive) or long_drive):
            scope = "region"
    mode = request.route_mode
    if mode == "auto":
        mode = "regional_loop" if scope != "city" else ("strict_stays" if len(places) > 1 else "urban")
    activities = [a for a in _ACTIVITIES if a in positive or a in request.preferences]
    if re.search(r"商场|逛街|购物|百货|超市", positive + " ".join(request.preferences)):
        activities.append("购物")

    def is_spot(term):
        return term not in (*places, *activities, origin, destination, "公共交通", "景点", "攻略")

    return _queries(PlanningBrief(
        scope=scope, route_mode=mode, requested_destinations=places, origin_hub=origin,
        destination_hub=destination, priority_spots=list(filter(is_spot, priority)),
        requested_spots=list(filter(is_spot, spots)), activities=activities, exclusions=exclusions,
        travel_mode="自驾" if driving else request.transportation,
        season=("winter", "spring", "summer", "autumn", "winter")[date.fromisoformat(request.start_date).month // 3],
    ))


async def parse_planning_intent(request: TripRequest, llm=None, *, on_response=None) -> PlanningBrief:
    """Only accept additional entities copied from the user's text. Never override explicit routing."""
    brief = build_rule_brief(request)
    text = (request.free_text_input or "").strip()
    if not (text or brief.scope != "city" or brief.route_mode == "regional_loop") or not callable(getattr(llm, "ainvoke", None)):
        return brief
    messages = [
        {"role": "system", "content": "仅从备注提取原文实体，返回 JSON 对象。origin_hub、destination_hub 为字符串，"
         "priority_spots、requested_spots、activities、exclusions 为字符串数组。不要推测或补充推荐。"},
        {"role": "user", "content": json.dumps({"places": brief.requested_destinations, "notes": text}, ensure_ascii=False)},
    ]
    try:
        response = await asyncio.wait_for(llm.ainvoke(messages, temperature=0, max_tokens=768), 8)
        if on_response:
            on_response(response)
        data = json.loads(response.content)
        enriched = brief.model_copy(deep=True)
        for key in ("priority_spots", "requested_spots", "activities", "exclusions"):
            values = data.get(key, [])
            if not isinstance(values, list):
                return brief
            additions = [v for v in values if isinstance(v, str) and 2 <= len(v) <= 20 and v in text]
            setattr(enriched, key, _unique(getattr(brief, key) + additions))
        for key in ("origin_hub", "destination_hub"):
            value = data.get(key)
            if (request.access.mode != "visits" and not getattr(brief, key)
                    and isinstance(value, str) and 2 <= len(value) <= 30 and value in text):
                setattr(enriched, key, value)
        return _queries(enriched)
    except Exception:
        return brief

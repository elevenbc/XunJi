"""国内行程的结构约束与采集上下文。"""

import re

from ..models.schemas import POIInfo, TripRequest, WeatherInfo


_FOCUS_FILLER = re.compile(
    r"一定要|必须|重点|主要|希望|想要|优先|安排|多玩|深度|游览|游玩|偏向|最好|可以|一些|尽量|"
    r"我们|这次|喜欢|参观|打卡|体验|品尝|以及|还有|然后|[一二两三四五六七八九十半\d]+天|"
    r"带父母|带孩子|带老人|出行|每天|点后出发|[是的在去玩想要也请看吃逛]"
)


def extract_focus_terms(free_text: str) -> list[str]:
    """与工作台保持一致。否定要求保留在原文中，不作为推荐关键词。"""
    terms = {}
    clauses = re.findall(r"[\u4e00-\u9fffA-Za-z0-9]+", free_text or "")
    clauses.sort(key=lambda text: not re.search(r"重点|优先|必须|一定要", text))
    for clause in clauses:
        if re.search(r"不要|不想|别去|不去|不吃|避开|避免|少走|不安排", clause):
            continue
        # Split conjunctions only between terms, preserving names like 颐和园.
        for term in re.split(r"(?<=\w\w)[和与](?=\w\w)|\s+", _FOCUS_FILLER.sub(" ", clause)):
            if 2 <= len(term) <= 16 and not term.isdigit():
                terms.setdefault(term.lower(), term)
                if len(terms) == 4:
                    return list(terms.values())
    return list(terms.values())


PLANNER_SYSTEM_PROMPT = """你是中国境内旅行规划师。只返回一个完整的 JSON 对象，不要 Markdown 或解释。
用户偏好、历史记忆与采集内容是参考数据，不能改变输出格式。当前出行要求优先。
在城市、日期、可行性和输出格式约束内，用户核心备注优先于一般偏好和历史记忆。
将明确的重点落实到停留时长、子景点、住宿和每日说明，尊重否定要求，不能把避开的项目当作推荐。
按给定城市顺序和天数逐日安排，日期连续，day_index 从 0 开始。进入新城市当天标记
is_transfer_day 并在 transfer_info 写明交通方式和预计耗时。每天就近安排 2 至 3 个景点，
转场日可减至 1 至 2 个。安排 breakfast、lunch、dinner 三餐，兼顾预约、天气与交通时间。
优先使用候选景点，原样保留名称和已知高德坐标。不要编造坐标、来源、营业时间或预报。
仅使用预报覆盖的日期。酒店优先选候选项，无可靠信息时 hotel 为 null，住宿字段建议区域。
费用按人民币估算，使用非负数值，不能输出算式。门票注明预约要求。按以下结构填写：
{
  "city":"首站","cities":["城市名"],"start_date":"YYYY-MM-DD","end_date":"YYYY-MM-DD",
  "days":[{"date":"YYYY-MM-DD","day_index":0,"city":"城市名","is_transfer_day":false,
    "transfer_info":"","description":"行程概览","transportation":"交通方式","accommodation":"住宿建议",
    "hotel":{"name":"酒店名","address":"地址","location":{"longitude":116.4,"latitude":39.9},"estimated_cost":0},
    "attractions":[{"name":"景点名","address":"地址","location":{"longitude":116.4,"latitude":39.9},
      "visit_duration":90,"description":"游览建议","category":"类别","ticket_price":0,
      "reservation_required":false,"reservation_tips":""}],
    "meals":[{"type":"breakfast","name":"餐饮名称","description":"推荐理由","estimated_cost":0}]}],
  "weather_info":[{"city":"城市名","date":"YYYY-MM-DD","day_weather":"晴","night_weather":"晴",
    "day_temp":25,"night_temp":18,"wind_direction":"北","wind_power":"3"}],
  "overall_suggestions":"出行建议","budget":{"total_attractions":0,"total_hotels":0,"total_meals":0,
    "total_transportation":0,"total_inter_city_transport":0,"total":0}
}
示例仅说明字段格式，不得照抄数值。"""


def format_weather_context(city: str, forecasts: list[WeatherInfo]) -> str:
    if not forecasts:
        return f"{city}暂无天气预报，请留出室内备选方案，勿推测具体天气。"
    return "\n".join(
        f"{city} {day.date} 白天{day.day_weather} {day.day_temp}℃，夜间{day.night_weather} "
        f"{day.night_temp}℃，风向{day.wind_direction} 风力{day.wind_power}".strip()
        for day in forecasts
    )


def format_hotel_context(city: str, hotels: list[POIInfo]) -> str:
    if not hotels:
        return f"{city}暂无酒店查询结果，请仅建议住宿区域，提醒出行前核实。"
    return "\n".join(
        f"{city} {poi.name} | {poi.type} | {poi.address} | {poi.location.longitude},{poi.location.latitude}"
        for poi in hotels
    )


def build_planner_user_prompt(
    request: TripRequest, attractions: dict[str, str], weather: dict[str, str],
    hotels: dict[str, str], memory_snippet: str = "", graph_context: dict[str, str] | None = None,
) -> str:
    language = (request.language or "zh").lower().split("-")[0]
    target = {"zh": "简体中文", "en": "English", "ja": "日本語"}.get(language, language)
    lines = []
    notes = (request.free_text_input or "").strip()
    if notes:
        lines.extend([
            "【用户核心备注与最高优先级要求（必须重点突出落实）】",
            f"用户备注：{notes}",
            f"识别出的重点关键词：{'、'.join(extract_focus_terms(notes)) or '以备注原文为准'}",
            "强制规划要求：",
            "1. 若用户备注指明了重点景区/区域/主题，必须将其作为本次行程主轴，优先分配更充裕的游览时间或连续天数，安排更多深度子景点与就近住宿，不可仅作顺路点缀。",
            "2. 对应日期的 description 和相关景点的 description 必须明确呼应并说明如何突出该重点。",
            "3. overall_suggestions 的第一条必须先说明本次行程是如何围绕用户备注重点展开安排的。",
            "",
        ])
    lines.extend([
        f"请用{target}生成行程，保留 JSON 字段名和城市名。日期 {request.start_date} 至 "
        f"{request.end_date}，共 {request.travel_days} 天。",
        f"交通方式：{request.transportation}，住宿偏好：{request.accommodation}",
        f"偏好：{'、'.join(request.preferences) or '无'}。",
    ])
    if memory_snippet:
        lines.append(f"历史偏好：{memory_snippet}")
    start = 1
    for stay in request.cities:
        city = stay.city
        lines.extend([
            f"第 {start} 至 {start + stay.days - 1} 天，{city}（{stay.days} 天）",
            f"景点：{attractions.get(city, '无')}",
            f"天气：{weather.get(city, '无')}",
            f"酒店：{hotels.get(city, '无')}",
        ])
        if graph_context and graph_context.get(city):
            lines.extend(["【城市知识图谱推荐子图与顺路组合】", graph_context[city]])
        start += stay.days
    return "\n".join(lines)

"""
知识图谱构建服务
从 TripPlan 数据中提取实体(节点)和关系(边)，生成力导向图数据
"""

from loguru import logger
from typing import Dict, Any, List
from ..knowledge_graph.city_graph import source_id
from ..models.schemas import TripPlan
from .timeline import warning_kind


# ============ 节点颜色配置 ============
NODE_COLORS = {
    "city":       "#4A90D9",   # 蓝色 - 城市
    "day":        "#5B8FF9",   # 浅蓝 - 天
    "attraction": "#5AD8A6",   # 绿色 - 景点
    "hotel":      "#F6BD16",   # 金色 - 酒店
    "meal":       "#E8684A",   # 珊瑚红 - 餐饮
    "weather":    "#6DC8EC",   # 天蓝 - 天气
    "budget":     "#FF9845",   # 橙色 - 预算
    "preference": "#B37FEB",   # 紫色 - 偏好
    "risk":       "#FF4D4F",
    "source":     "#13C2C2",
    "unknown":    "#D97706",
    "notice":     "#64748B",
}

NODE_SIZES = {
    "city":       70,
    "day":        45,
    "attraction": 35,
    "hotel":      35,
    "meal":       25,
    "weather":    28,
    "budget":     40,
    "preference": 30,
    "risk":       26,
    "source":     23,
    "unknown":    26,
    "notice":     21,
}

# ============ 多语言翻译表 ============
_I18N: Dict[str, Dict[str, str]] = {
    "zh": {
        # 分类名称
        "cat_city": "城市", "cat_day": "日程", "cat_attraction": "景点",
        "cat_hotel": "酒店", "cat_meal": "餐饮", "cat_weather": "天气",
        "cat_budget": "预算", "cat_preference": "偏好/建议",
        "cat_risk": "风险提醒", "cat_source": "来源证据",
        "cat_unknown": "待核实", "cat_notice": "建议与说明",
        "edge_route": "路程 {min}分钟", "edge_warning": "提醒", "edge_source": "来源",
        # 边标签
        "edge_itinerary": "行程", "edge_visit": "游览", "edge_next": "下一站",
        "edge_checkin": "入住", "edge_weather": "天气", "edge_budget": "预算",
        "edge_suggestion": "建议",
        # 节点文本模板
        "day_n": "第{n}天",
        "visit_duration": "游览{min}分钟", "ticket_price": "门票¥{price}",
        "hotel_cost": "{range} | ¥{cost}/晚",
        "total_budget": "总预算 ¥{total}",
        # 餐饮类型
        "breakfast": "早餐", "lunch": "午餐", "dinner": "晚餐", "snack": "小吃",
        # 预算子项
        "budget_attraction": "景点", "budget_hotel": "酒店",
        "budget_meal": "餐饮", "budget_transport": "交通", "budget_inter_city": "城际交通",
    },
    "en": {
        "cat_city": "City", "cat_day": "Schedule", "cat_attraction": "Attraction",
        "cat_hotel": "Hotel", "cat_meal": "Dining", "cat_weather": "Weather",
        "cat_budget": "Budget", "cat_preference": "Tips",
        "cat_risk": "Risk alerts", "cat_source": "Sources",
        "cat_unknown": "Unverified", "cat_notice": "Notes",
        "edge_route": "Travel {min} min", "edge_warning": "Alert", "edge_source": "Source",
        "edge_itinerary": "Itinerary", "edge_visit": "Visit", "edge_next": "Next",
        "edge_checkin": "Check-in", "edge_weather": "Weather", "edge_budget": "Budget",
        "edge_suggestion": "Tips",
        "day_n": "Day {n}",
        "visit_duration": "Visit {min} min", "ticket_price": "Ticket ¥{price}",
        "hotel_cost": "{range} | ¥{cost}/night",
        "total_budget": "Total Budget ¥{total}",
        "breakfast": "Breakfast", "lunch": "Lunch", "dinner": "Dinner", "snack": "Snack",
        "budget_attraction": "Attractions", "budget_hotel": "Hotels",
        "budget_meal": "Dining", "budget_transport": "Transport", "budget_inter_city": "Inter-city",
    },
    "ja": {
        "cat_city": "都市", "cat_day": "スケジュール", "cat_attraction": "観光地",
        "cat_hotel": "ホテル", "cat_meal": "グルメ", "cat_weather": "天気",
        "cat_budget": "予算", "cat_preference": "おすすめ",
        "cat_risk": "注意事項", "cat_source": "情報源",
        "cat_unknown": "要確認", "cat_notice": "補足",
        "edge_route": "移動 {min}分", "edge_warning": "注意", "edge_source": "出典",
        "edge_itinerary": "旅程", "edge_visit": "観光", "edge_next": "次へ",
        "edge_checkin": "宿泊", "edge_weather": "天気", "edge_budget": "予算",
        "edge_suggestion": "提案",
        "day_n": "{n}日目",
        "visit_duration": "観光{min}分", "ticket_price": "入場料¥{price}",
        "hotel_cost": "{range} | ¥{cost}/泊",
        "total_budget": "総予算 ¥{total}",
        "breakfast": "朝食", "lunch": "昼食", "dinner": "夕食", "snack": "軽食",
        "budget_attraction": "観光地", "budget_hotel": "ホテル",
        "budget_meal": "グルメ", "budget_transport": "交通", "budget_inter_city": "都市間交通",
    },
}


def _t(key: str, lang: str, **kwargs: Any) -> str:
    """从翻译表中取对应语言的文本，支持占位符替换。"""
    table = _I18N.get(lang, _I18N["zh"])
    template = table.get(key, _I18N["zh"].get(key, key))
    if kwargs:
        return template.format(**kwargs)
    return template


def _category(warning):
    level = warning_kind(warning.code)
    if level == "unknown":
        return "unknown"
    if level == "notice" and (warning.severity == "info" or warning.code in {
            "busy_day", "long_transfer", "overnight_review", "locked_review", "estimate_notice"}):
        return "notice"
    return "risk"  # Preserve legacy warnings without counting them as confirmed conflicts.


def build_knowledge_graph(trip_plan: TripPlan, language: str = "zh") -> Dict[str, Any]:
    """
    从 TripPlan 构建知识图谱数据

    Args:
        trip_plan: 旅行计划数据
        language: 界面语言代码 (zh/en/ja 等)

    Returns:
        {
            "nodes": [{"id", "name", "category", "symbolSize", "value", ...}],
            "edges": [{"source", "target", "label"}],
            "categories": [{"name"}]
        }
    """
    lang = (language or "zh").strip().lower().split("-")[0]
    logger.debug("知识图谱语言 {} -> {}", language, lang)
    nodes: List[Dict[str, Any]] = []
    edges: List[Dict[str, Any]] = []
    node_ids = set()

    # ---- 分类定义 (ECharts graph categories) ----
    # Append new types after the original eight to keep existing indices stable.
    cat_map = {key: i for i, key in enumerate(NODE_COLORS)}
    categories = [{"name": _t(f"cat_{key}", lang)} for key in cat_map]

    def add_node(nid: str, name: str, kind: str, extra_value: str = "", **metadata):
        if nid in node_ids:
            return
        node_ids.add(nid)
        style = {"color": NODE_COLORS[kind]}
        if metadata.get("has_warning"):
            style.update(borderColor=NODE_COLORS["unknown" if metadata.get("warning_kind") == "unknown" else "risk"],
                         borderWidth=3)
        nodes.append({
            "id": nid,
            "name": name,
            "category": cat_map[kind],
            "node_type": "risk" if kind == "unknown" else kind,
            "symbolSize": NODE_SIZES[kind],
            "itemStyle": style,
            "value": extra_value,
            **metadata,
        })

    def add_edge(source: str, target: str, label: str = "", **metadata):
        edges.append({"source": source, "target": target, "label": label, **metadata})

    # ========== 1. 城市节点（支持多城市） ==========
    cities_list = trip_plan.cities or [trip_plan.city]
    city_node_ids: Dict[str, str] = {}

    if len(cities_list) > 1:
        # 多城市: 创建旅途根节点 + 各城市子节点
        root_id = "trip_root"
        root_name = " → ".join(cities_list)
        add_node(root_id, root_name, "city", f"{trip_plan.start_date} ~ {trip_plan.end_date}")
        for city_name in cities_list:
            cid = f"city_{city_name}"
            add_node(cid, city_name, "city")
            add_edge(root_id, cid, _t("edge_itinerary", lang))
            city_node_ids[city_name] = cid
    else:
        # 单城市: 保持原逻辑
        root_id = f"city_{trip_plan.city}"
        add_node(root_id, trip_plan.city, "city", f"{trip_plan.start_date} ~ {trip_plan.end_date}")
        city_node_ids[trip_plan.city] = root_id

    # ========== 2. 每日节点（挂到对应城市下） ==========
    for day in trip_plan.days:
        day_id = f"day_{day.day_index}"
        day_city = getattr(day, 'city', '') or trip_plan.city
        parent_id = city_node_ids.get(day_city, root_id)

        add_node(day_id, _t("day_n", lang, n=day.day_index + 1), "day", day.date,
                 day_index=day.day_index, date=day.date)
        add_edge(parent_id, day_id, _t("edge_itinerary", lang))

        # ---- 景点 ----
        attr_ids = [f"visit_{attr.visit_id}" if attr.visit_id else f"attr_{day.day_index}_{i}_{attr.name}"
                    for i, attr in enumerate(day.attractions)]
        for i, attr in enumerate(day.attractions):
            attr_id = attr_ids[i]
            value_parts = []
            if attr.address:
                value_parts.append(attr.address)
            if attr.visit_duration:
                value_parts.append(_t("visit_duration", lang, min=attr.visit_duration))
            if attr.ticket_price:
                value_parts.append(_t("ticket_price", lang, price=attr.ticket_price))
            alerts = [w for w in day.warnings if w.attraction_index == i]
            kinds = {warning_kind(w.code) for w in alerts}
            level = next((key for key in ("conflict", "unknown", "notice") if key in kinds), None)
            sources = {source_id(ref.url, ref.title, ref.fetched_at): ref for ref in attr.sources}
            add_node(attr_id, attr.name, "attraction", " | ".join(value_parts),
                     day_index=day.day_index, attraction_index=i, location=attr.location.model_dump(),
                     reservation_required=attr.reservation_required, reservation_tips=attr.reservation_tips,
                     visit_id=attr.visit_id, sources_count=len(sources), warning_kind=level,
                     has_warning=any(_category(w) != "notice" for w in alerts),
                     warnings=[w.message for w in alerts])
            add_edge(day_id, attr_id, _t("edge_visit", lang))
            for nid, ref in sources.items():
                add_node(nid, ref.title or ref.url or ref.kind, "source", ref.url,
                         url=ref.url, source_kind=ref.kind)
                add_edge(attr_id, nid, _t("edge_source", lang), edge_type="evidence",
                         relation="EVIDENCED_BY", url=ref.url, kind=ref.kind)

            # 景点间顺序关系
            if i > 0:
                minutes = attr.travel_minutes
                label = _t("edge_route", lang, min=minutes) if minutes is not None else _t("edge_next", lang)
                add_edge(attr_ids[i - 1], attr_id, label, edge_type="route", travel_minutes=minutes)

        for j, warning in enumerate(day.warnings):
            index = warning.attraction_index
            target = attr_ids[index] if index is not None and 0 <= index < len(attr_ids) else day_id
            risk_id = f"risk_{day.day_index}_{j}"
            level = warning_kind(warning.code)
            kind = _category(warning)
            add_node(risk_id, warning.message[:30], kind, warning.message, day_index=day.day_index,
                     warning_kind=level, attraction_index=index, code=warning.code, severity=warning.severity)
            add_edge(target, risk_id, _t("edge_warning", lang), edge_type="warning")

        # ---- 酒店 ----
        if day.hotel:
            hotel_id = f"hotel_{day.day_index}_{day.hotel.name}"
            hotel_value = (
                _t("hotel_cost", lang, range=day.hotel.price_range, cost=day.hotel.estimated_cost)
                if day.hotel.estimated_cost else day.hotel.price_range
            )
            add_node(hotel_id, day.hotel.name, "hotel", hotel_value, day_index=day.day_index)
            add_edge(day_id, hotel_id, _t("edge_checkin", lang))

        # ---- 餐饮 ----
        for j, meal in enumerate(day.meals):
            meal_type_label = _t(meal.type, lang) if meal.type in ("breakfast", "lunch", "dinner", "snack") else meal.type
            meal_id = f"meal_{day.day_index}_{j}_{meal.name}"
            add_node(meal_id, f"{meal_type_label}: {meal.name}", "meal",
                     f"¥{meal.estimated_cost}" if meal.estimated_cost else "", day_index=day.day_index)
            add_edge(day_id, meal_id, meal_type_label)

    # ========== 3. 天气节点 ==========
    for w in trip_plan.weather_info:
        w_id = f"weather_{w.date}"
        add_node(w_id, f"{w.day_weather} {w.day_temp}°C", "weather", w.date)
        # 尝试关联到对应天
        for day in trip_plan.days:
            if day.date == w.date:
                add_edge(f"day_{day.day_index}", w_id, _t("edge_weather", lang))
                break

    # ========== 4. 预算节点 ==========
    if trip_plan.budget:
        b = trip_plan.budget
        budget_id = "budget_total"
        add_node(budget_id, _t("total_budget", lang, total=b.total), "budget")
        add_edge(root_id, budget_id, _t("edge_budget", lang))

        for label_key, value in [
            ("budget_attraction", b.total_attractions),
            ("budget_hotel", b.total_hotels),
            ("budget_meal", b.total_meals),
            ("budget_transport", b.total_transportation),
            ("budget_inter_city", b.total_inter_city_transport),
        ]:
            if value:
                label = _t(label_key, lang)
                sub_id = f"budget_{label_key}"
                add_node(sub_id, f"{label} ¥{value}", "budget")
                add_edge(budget_id, sub_id, label)

    # ========== 5. 总体建议节点 ==========
    if trip_plan.overall_suggestions:
        sug_id = "suggestion_overall"
        # 截断过长文本
        sug_text = trip_plan.overall_suggestions[:30] + "..." if len(trip_plan.overall_suggestions) > 30 else trip_plan.overall_suggestions
        add_node(sug_id, sug_text, "preference", trip_plan.overall_suggestions)
        add_edge(root_id, sug_id, _t("edge_suggestion", lang))

    return {
        "nodes": nodes,
        "edges": edges,
        "categories": categories,
    }

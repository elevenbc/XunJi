"""Grounding checks for requested activities and the final candidate lineage."""
import re

# A missing match is a review hint, not proof the activity is unavailable.
ACTIVITIES = {
    "乘竹筏": ("竹筏", "乘筏|竹筏|撑筏"),
    "品茶": ("品茶|喝茶|饮茶", "品茶|喝茶|饮茶|喝早茶|喝一泡|茶室品|试茶"),
    "酿酒遗址": ("酿酒遗址|酒坊遗址|古代酿酒", "酒坊遗址|酿酒遗址|古窖池|古酒窖"),
    "海洋生物": ("海洋生物|海底世界", "海洋生物|水族馆|海洋馆|海洋世界|海底隧道"),
    "引水工程": ("地下引水|地下水利", "地下引水|坎儿井|地下水利|地下暗渠"),
    "徒步": ("徒步", "徒步|步道|登山|步行穿越"),
    "骑行": ("骑行", "骑行|骑车|骑自行车"),
    "看日出": ("日出", "日出|朝阳初升"),
    "看日落": ("日落|夕阳", "日落|夕阳|落日"),
    "夜景": ("夜景|夜游", "夜景|夜游|灯光秀|夜色"),
    "滑雪": ("滑雪", "滑雪|雪道"),
    "小吃": ("小吃", "小吃|小食|风味美食"),
}
NEGATIVE = re.compile(r"不去|不要|不想|未安排|不安排|不含|不坐|不乘|无法|不建议|避免|避开|跳过|取消|禁止|未能|放弃")


def positive(text, pattern):
    return any(re.search(pattern, part) and not NEGATIVE.search(part)
               for part in re.split(r"[，。；、,;\n]", text))


def gaps(plan, request_text):
    visits = [s.name + " " + s.description for day in plan.days for s in day.attractions]
    visits.extend(m.name + " " + (m.description or "") for day in plan.days for m in day.meals)
    return [label for label, (ask, support) in ACTIVITIES.items()
            if positive(request_text, ask) and not any(positive(text, support) for text in visits)]


def record_outcome(plan, registry, metrics):
    selected = {}
    for day in plan.days:
        for stop in day.attractions:
            candidate = registry.by_id.get(stop.candidate_id)
            if (not candidate or candidate.role != "attraction" or stop.name not in (candidate.name, candidate.name_zh)
                    or (stop.poi_id and candidate.poi_id and candidate.poi_id != stop.poi_id)):
                candidate = registry.identify(stop, day.city)
            if candidate:
                stop.candidate_id = candidate.candidate_id
                stop.retrieval_channels = list(candidate.channels)
                selected.setdefault(stop.candidate_id, []).append(stop.visit_id)
            else:
                stop.candidate_id = ""
                stop.retrieval_channels = ["map_relocation"] if stop.poi_id else ["unmatched"]
    metrics.candidate_trace = [
        {"id": c.candidate_id, "name": c.name, "channels": c.channels, "has_evidence": bool(c.experience),
         "drafted": c.candidate_id in metrics.draft_ids, "visits": selected.get(c.candidate_id, [])}
        for c in registry.by_id.values() if c.role == "attraction"
    ]
    metrics.experience_gaps = gaps(plan, plan.focus_notes)
    for label in metrics.experience_gaps:
        plan.collection_notices.append(f"具体站点中未确认「{label}」体验，请核实活动或替换候选。")

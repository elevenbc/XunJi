"""Deterministic city subgraph selection and compact planner context."""

import re
from dataclasses import dataclass, field

from ..planner.candidates import is_attraction_poi, normalize_poi_name
from ..services.geo import is_domestic
from ..storage.knowledge_repository import KnowledgeRepository
from .city_graph import CityKnowledgeGraph
from .hybrid import Ranker, excluded, INDOOR
from ..storage.database import get_default_db_path


@dataclass
class GraphRAGContext:
    city: str
    selected_pois: list[dict] = field(default_factory=list)
    paired_routes: list[dict] = field(default_factory=list)
    zone_clusters: dict[str, list[str]] = field(default_factory=dict)
    weather_guidance: str = ""
    prompt_text: str = ""
    stats: dict = field(default_factory=dict)
    gap_queries: list[str] = field(default_factory=list)
    gap_hits: list[str] = field(default_factory=list)
    required_pois: list[dict] = field(default_factory=list)
    nearby_pois: list[dict] = field(default_factory=list)

    @property
    def all_pois(self):
        return [*self.required_pois, *self.selected_pois, *self.nearby_pois]


def _adverse_weather(forecasts: list, snow_activity: bool = False) -> bool:
    for day in forecasts:
        if isinstance(day, str):
            text = day
        elif isinstance(day, dict):
            text = " ".join(str(value) for key, value in day.items() if key != "city")
        else:
            text = f"{getattr(day, 'day_weather', '')} {getattr(day, 'night_weather', '')}"
        if snow_activity:
            text = text.replace("雪", "")
        if any(word in text for word in ("雨", "雪", "雷", "台风", "沙尘")):
            return True
    return False


def _prompt(context: GraphRAGContext) -> str:
    candidates = []
    tips = []
    for poi in context.all_pois:
        name = poi["name"]
        coords = ""
        if poi["sources"] and is_domestic(poi["longitude"], poi["latitude"]):
            coords = f"，{poi['longitude']},{poi['latitude']}"
        status = "" if coords else "，待核验来源和位置"
        candidates.append(f"{name}（{poi['category']}，{poi['recommended_duration']}分钟{coords}{status}）")
        booking = poi["reservation_tips"] or ("需预约" if poi["reservation_required"] else "")
        advice = "，".join(part[:80] for part in (poi["pitfalls"], booking) if part)
        if advice:
            tips.append(f"{name}：{advice}")
    a = len(context.required_pois)
    b = a + len(context.selected_pois)
    lines = []
    if a:
        lines.append("用户点名景点（优先保留，待核验项须先查地图）：" + "、".join(candidates[:a]))
    if b > a:
        lines.append(f"{context.city}候选景点：" + "、".join(candidates[a:b]))
    if candidates[b:]:
        lines.append("顺路备选（仅按直线距离筛选，须核验车程）：" + "、".join(candidates[b:]))
    nearby, mentions = [], []
    for r in context.paired_routes:
        label = f"{r['source']} ↔ {r['target']}"
        if r["nearby"]:
            extra = f"，共现×{r['weight']:g}" if r["relation"] == "PAIRED_WITH" else ""
            nearby.append(f"{label}（直线{r['distance_km']:g}km{extra}）")
        else:
            mentions.append(f"{label}（共现×{r['weight']:g}）")
    if nearby:
        lines.append("同城近邻 NEAR_BY · 核验车程后再组合：" + "；".join(nearby))
    if mentions:
        lines.append("同篇攻略共现 PAIRED_WITH（可能跨区，需独立核验车程）：" + "；".join(mentions))
    if context.zone_clusters:
        lines.append("片区分布：" + "；".join(
            f"{zone}：{'、'.join(names)}" for zone, names in context.zone_clusters.items()))
    if tips:
        lines.append("重点避坑与预约提示：" + "；".join(tips))
    if context.weather_guidance:
        lines.append("天气适配建议：" + context.weather_guidance)
    return "\n".join(lines)



def _reliable(p):
    return bool(p["sources"] and is_domestic(p["longitude"], p["latitude"]))


def route_neighbors(graph, ranked, anchors, limit=3):
    """Only geographic edges can justify a detour. Co-mentions never add to distance."""
    if limit <= 0:
        return []
    eligible = set(ranked) - set(anchors)
    best = {}
    for i, k in enumerate(anchors):
        if not _reliable(graph.pois[k]):
            continue
        for other, edges in graph.graph[k].items():
            if other not in eligible or "NEAR_BY" not in edges or not _reliable(graph.pois[other]):
                continue
            km = edges["NEAR_BY"].get("distance_km")
            if km is not None and 0 <= km <= 3:
                pair = (i, km, other)
                best[other] = min(pair, best.get(other, pair))
    return sorted(best, key=best.get)[:limit]


def _routes(graph, keys, limit):
    routes = []
    seen = set()
    for a, b in graph.graph.subgraph(keys).edges():
        a, b = sorted((a, b))
        if (a, b) in seen:
            continue
        seen.add((a, b))
        edges = graph.graph[a][b]
        km = edges.get("NEAR_BY", {}).get("distance_km")
        nearby = (km is not None and 0 <= km <= 3 and _reliable(graph.pois[a]) and _reliable(graph.pois[b]))
        if not nearby and "PAIRED_WITH" not in edges:
            continue
        edge = edges.get("PAIRED_WITH") or edges["NEAR_BY"]
        routes.append({"source": graph.pois[a]["name"], "target": graph.pois[b]["name"],
                       "nearby": nearby, "relation": edge["relation"], "weight": edge["weight"],
                       "distance_km": km if nearby else None})
    routes.sort(key=lambda r: (not r["nearby"], r["relation"] != "PAIRED_WITH",
                               r["distance_km"] if r["nearby"] else -r["weight"], r["source"], r["target"]))
    return routes[:max(0, limit)]


def _fill_gaps(context, ranker, ranked, selected, goals, adverse, forbidden):
    terms = list(dict.fromkeys(normalize_poi_name(t) for t in goals if t))
    if adverse:
        terms.insert(0, "雨天室内")
    for term in terms:
        if len(context.gap_queries) >= 4:
            break
        if len(term) < 2 or any(x in term for x in forbidden) or ranker.resolve(term):
            continue
        # Only supplement activity/indoor gaps. A substring cannot stand in for a named POI.
        def matches(k):
            if not _reliable(ranker.pois[k]):
                return False
            if term == "雨天室内":
                return any(x in ranker.docs[k] for x in INDOOR)
            return term in ranker.pois[k]["tags"]
        if any(matches(k) for k in selected):
            continue
        context.gap_queries.append(term)
        hit = next((k for k in ranked if matches(k)), None)
        if hit:
            selected.append(hit)
            context.gap_hits.append(ranker.pois[hit]["name"])


def retrieve_city_subgraph(
    city: str, *, preferences: list[str] | None = None, weather_forecasts: list | None = None,
    free_text: str = "", repository: KnowledgeRepository | None = None,
    allow_shopping: bool = False, top_k_pois: int = 12, top_k_pairs: int = 8,
    top_k_neighbors: int = 3, required: list[str] | None = None,
    goals: list[str] | None = None, exclusions: list[str] | None = None,
) -> GraphRAGContext:
    graph = CityKnowledgeGraph(city, repository)
    context = GraphRAGContext(city=graph.city, stats=graph.stats())
    if not graph.pois or top_k_pois <= 0:
        return context

    snow_activity = bool(re.search(r"滑雪|赏雪|冰雪|玩雪|雪场|雪景|滑冰", " ".join([*(preferences or []), free_text])))
    adverse = _adverse_weather(weather_forecasts or [], snow_activity)
    if adverse:
        context.weather_guidance = "天气含降水/恶劣天气，已优先召回室内/展馆类景点作为备选"
    prefs = list(dict.fromkeys(p.strip().casefold() for p in preferences or [] if p.strip()))
    forbidden = [t for x in exclusions or [] if (t := normalize_poi_name(x))]
    ranker = Ranker({k: p for k, p in graph.pois.items()
                     if is_attraction_poi(p["name"], p["category"], allow_shopping=allow_shopping)
                     and not excluded(p, forbidden)})
    db_path = repository.db_path if repository is not None else get_default_db_path()
    ranked = ranker.retrieve(db_path, graph.city, free_text.strip(), prefs, adverse, context.stats)
    pins = []
    for term in [*(required or []), *(goals or [])]:
        key = ranker.resolve(term)
        if key and key not in pins:
            pins.append(key)
            if term in (goals or []) and key not in ranked[:top_k_pois] and len(context.gap_queries) < 4:
                context.gap_queries.append(term)
                context.gap_hits.append(graph.pois[key]["name"])
    selected = [k for k in ranked if k not in pins][:top_k_pois]
    anchors = pins + selected
    if goals is not None:
        _fill_gaps(context, ranker, ranked, anchors, goals, adverse, forbidden)
    extra = anchors[len(pins) + len(selected):]
    neighbors = route_neighbors(graph, ranked, anchors, top_k_neighbors)
    context.required_pois = [graph.pois[k] for k in pins]
    context.selected_pois = [graph.pois[k] for k in selected + extra]
    context.nearby_pois = [graph.pois[k] for k in neighbors]
    for poi in context.all_pois:
        if poi["zone"]:
            context.zone_clusters.setdefault(poi["zone"], []).append(poi["name"])
    context.paired_routes = _routes(graph, anchors + neighbors, top_k_pairs)
    context.prompt_text = _prompt(context) if context.all_pois else ""
    return context

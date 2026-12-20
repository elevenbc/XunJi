"""Deterministic city subgraph selection and compact planner context."""

import math
import re
from dataclasses import dataclass, field

from ..planner.candidates import is_attraction_poi, normalize_poi_name
from ..services.geo import is_domestic
from ..storage.knowledge_repository import KnowledgeRepository
from .city_graph import CityKnowledgeGraph, ROUTE_RELATIONS, edge_label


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


def _score(poi: dict, degree: float, preferences: set[str], free_text: str, adverse: bool) -> float:
    fields = [poi["name"], poi["category"], poi["zone"], poi["summary"], *poi["tags"]]
    text = " ".join(fields).casefold()
    score = math.log1p(poi["mention_count"]) + degree
    score += 4 * sum(pref in text for pref in preferences)
    if free_text and (free_text in text or any(
        field.casefold() in free_text for field in fields if len(field) >= 2
    )):
        score += 5
    elif free_text and any(pair in free_text for pair in re.findall(r"(?=([一-鿿]{2}))", text)):
        # Partial Chinese matches such as “想逛博物馆” and “城市博物馆”.
        score += 2
    if adverse and any(cue in text for cue in (
        "室内", "博物馆", "美术馆", "纪念馆", "展馆", "科技馆", "书店", "商场", "演艺"
    )):
        score += 5
    return score


def _expand(city_graph: CityKnowledgeGraph, ranked: list[str], limit: int) -> list[str]:
    if len(ranked) <= limit:
        return ranked
    # Reserve half the budget for strong route neighbors. Only POI edges
    # participate, so sharing a tag or a district cannot create a route.
    seeds = ranked[:(limit + 1) // 2]
    selected = set(seeds)
    strength = {}
    for _, other, data in city_graph.graph.edges(seeds, data=True):
        if other not in selected and data["relation"] in ROUTE_RELATIONS:
            strength[other] = max(strength.get(other, 0), data["weight"])
    rest = ranked[len(seeds):]
    selected.update(sorted(rest, key=lambda key: -strength.get(key, 0))[:limit - len(seeds)])
    return [key for key in ranked if key in selected]


def _prompt(context: GraphRAGContext) -> str:
    candidates = []
    tips = []
    for poi in context.selected_pois:
        name = poi["name"]
        coords = ""
        if is_domestic(poi["longitude"], poi["latitude"]):
            coords = f"，{poi['longitude']},{poi['latitude']}"
        candidates.append(f"{name}（{poi['category']}，{poi['recommended_duration']}分钟{coords}）")
        booking = poi["reservation_tips"] or ("需预约" if poi["reservation_required"] else "")
        advice = "，".join(part[:80] for part in (poi["pitfalls"], booking) if part)
        if advice:
            tips.append(f"{name}：{advice}")
    lines = [f"{context.city}候选景点：" + "、".join(candidates)]
    nearby, mentions = [], []
    for r in context.paired_routes:
        label = f"{r['source']} ↔ {r['target']}"
        if r["relation"] == "NEAR_BY" or r.get("nearby"):
            nearby.append(f"{label}（{edge_label(r)}）")
        else:
            mentions.append(f"{label}（共现×{r['weight']:g}）")
    if nearby:
        lines.append("同城近邻 NEAR_BY · 高频顺路组合：" + "；".join(nearby))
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


def _fill_gaps(graph, context, selected, ranked, goals, excluded, adverse):
    """One bounded second pass over this city's graph, never across homonymous cities."""
    def reliable(key):
        poi = graph.pois[key]
        return (poi["sources"] and is_domestic(poi["longitude"], poi["latitude"])
                and not any(x and x in poi["name"] for x in excluded))

    def matches(key, term):
        poi = graph.pois[key]
        if term == "雨天室内":
            return any(x in " ".join([poi["name"], poi["category"], *poi["tags"]])
                       for x in ("室内", "博物馆", "科技馆", "美术馆", "纪念馆"))
        return term in normalize_poi_name(poi["name"]) or term in poi["tags"]

    terms = list(dict.fromkeys(normalize_poi_name(t) for t in goals if t))
    if adverse:
        terms.insert(0, "雨天室内")
    for term in terms:
        if len(context.gap_queries) >= 4:
            break
        if (len(term) < 2 or any(x and x in term for x in excluded)
                or any(reliable(k) and matches(k, term) for k in selected)):
            continue
        context.gap_queries.append(term)
        seed = next((k for k in ranked if k not in selected and reliable(k) and matches(k, term)), None)
        if seed is None:
            continue
        selected.append(seed)
        context.gap_hits.append(graph.pois[seed]["name"])
        # Co-mentions alone cannot justify a nearby recommendation.
        nearby = next((k for k in ranked if k not in selected and graph.graph.has_edge(seed, k, "NEAR_BY")
                       and reliable(k)), None)
        if nearby:
            selected.append(nearby)


def retrieve_city_subgraph(
    city: str, *, preferences: list[str] | None = None, weather_forecasts: list | None = None,
    free_text: str = "", repository: KnowledgeRepository | None = None,
    allow_shopping: bool = False, top_k_pois: int = 12, top_k_pairs: int = 8,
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
    prefs = {p.strip().casefold() for p in preferences or [] if p.strip()}
    query = free_text.strip().casefold()
    scores = {key: _score(poi, graph.route_degree(key), prefs, query, adverse)
              for key, poi in graph.pois.items()
              if is_attraction_poi(poi["name"], poi["category"], allow_shopping=allow_shopping)
              and not any(x and x in poi["name"] for x in exclusions or [])}
    ranked = sorted(scores, key=lambda key: (-scores[key], key))
    selected = _expand(graph, ranked, top_k_pois)
    if goals is not None:
        _fill_gaps(graph, context, selected, ranked, goals, exclusions or [], adverse)
    for key in selected:
        poi = graph.pois[key]
        context.selected_pois.append(poi)
        if poi["zone"]:
            context.zone_clusters.setdefault(poi["zone"], []).append(poi["name"])

    routes = []
    for a, b, edge in graph.graph.subgraph(selected).edges(data=True):
        a, b = sorted((a, b))
        routes.append({"source": graph.pois[a]["name"], "target": graph.pois[b]["name"],
                       "nearby": graph.graph.has_edge(a, b, "NEAR_BY"),
                       "relation": edge["relation"], "weight": edge["weight"],
                       "distance_km": edge.get("distance_km")})
    routes.sort(key=lambda r: (-r["weight"], r["source"], r["target"], r["relation"]))
    context.paired_routes = routes[:max(0, top_k_pairs)]
    context.prompt_text = _prompt(context)
    return context

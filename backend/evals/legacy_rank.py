"""Frozen pre-hybrid ranking and 6+6 selection, only for offline comparisons."""
import math
import re

from app.knowledge_graph.city_graph import CityKnowledgeGraph, ROUTE_RELATIONS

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

"""Matched evidence slots for the five retrieval arms. No production state is changed."""
from app.knowledge_graph.city_graph import CityKnowledgeGraph
from app.knowledge_graph.hybrid import Ranker, excluded
from app.knowledge_graph.retriever import GraphRAGContext, _adverse_weather, _prompt, _routes, route_neighbors
from app.knowledge_graph.vectors import similarities
from app.planner.candidates import is_attraction_poi, normalize_poi_name
from .legacy_rank import _expand, _score

ARMS = {"R1": "legacy_graph", "R2": "bm25", "R3": "qwen", "R4": "bm25+qwen", "R5": "bm25+qwen+graph"}


def matched_context(arm, city, *, repository, preferences=None, weather_forecasts=None,
                    free_text="", allow_shopping=False, required=None, exclusions=None, goals=None,
                    top_k_pois=12, top_k_neighbors=3, top_k_pairs=8):
    """Use identical pins, filters, context template and 15 non-pin slots, no variable gap expansion."""
    graph = CityKnowledgeGraph(city, repository)
    ctx = GraphRAGContext(city=graph.city, stats=graph.stats())
    if not graph.pois:
        return ctx
    ctx.stats["retrieval"] = ARMS[arm]
    blocked = [normalize_poi_name(t) for t in exclusions or [] if t]
    ranker = Ranker({k:p for k,p in graph.pois.items()
                     if is_attraction_poi(p["name"], p["category"], allow_shopping=allow_shopping)
                     and not excluded(p, blocked)})
    prefs = list(dict.fromkeys(t.strip().lower() for t in preferences or [] if t.strip()))
    adverse = _adverse_weather(weather_forecasts or [], any(t in free_text for t in ("滑雪", "赏雪", "冰雪")))
    pins = list(dict.fromkeys(k for t in [*(required or []), *(goals or [])] if (k := ranker.resolve(t))))
    raw = free_text.strip()
    query = " ".join([raw, *prefs]).strip()
    total = top_k_pois + top_k_neighbors
    if arm == "R1":
        scores = {k:_score(p, graph.route_degree(k), set(prefs), raw.casefold(), adverse)
                  for k,p in ranker.pois.items() if k not in pins}
        chosen = _expand(graph, sorted(scores, key=lambda k:(-scores[k], k)), total)
    else:
        dense = None
        if arm != "R2" and query and ranker.docs:
            dense = similarities(repository.db_path, graph.city, ranker.docs, query, "qwen")
        ranking = ranker.rank(raw, prefs, adverse, dense=dense, lexical=arm != "R3")
        pool = [k for k in ranking if k not in pins]
        chosen = pool[:total]
        if arm == "R5":
            seeds = pool[:top_k_pois]
            nearby = route_neighbors(graph, pool, pins + seeds, limit=top_k_neighbors)
            chosen = list(dict.fromkeys(seeds + nearby + pool))[:total]
    ctx.required_pois = [graph.pois[k] for k in pins]
    ctx.selected_pois = [graph.pois[k] for k in chosen]
    if arm in ("R1", "R5"):
        ctx.paired_routes = _routes(graph, pins + chosen, top_k_pairs)
    for p in ctx.all_pois:
        if p["zone"]:
            ctx.zone_clusters.setdefault(p["zone"], []).append(p["name"])
    ctx.prompt_text = _prompt(ctx) if ctx.all_pois else ""
    return ctx


def benchmark(root):
    """No LLM or map access. Evaluate the full common slot budget, including graph additions."""
    import csv
    from pathlib import Path
    from statistics import mean
    from .hybrid import dcg, CASES, CHECK
    from app.storage.knowledge_repository import KnowledgeRepository
    repo = KnowledgeRepository(root / "final347.db", read_only=True)
    rows = []
    for source in (CASES, CHECK):
        for line in source.read_text("utf8").splitlines():
            city, query, gold = line.split("\t")
            refs = set(gold.split("|"))
            for arm in ARMS:
                ctx = matched_context(arm, city, repository=repo, free_text=query)
                names = [p["name"] for p in ctx.selected_pois]
                assert len(names) == 15 and not ctx.required_pois
                hits = [int(n in refs) for n in names]
                rows.append(dict(sample=source.stem, arm=arm, city=city, query=query, gold=gold,
                                 top3=int(any(hits[:3])), hit=int(any(hits)), recall=sum(hits) / len(refs),
                                 ndcg=dcg(hits)/dcg([1]*min(len(refs), 15)), names="、".join(names)))
    with (root/"retrieval-15.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        out = csv.DictWriter(stream, fieldnames=list(rows[0]))
        out.writeheader()
        out.writerows(rows)
    for arm in ARMS:
        group = [r for r in rows if r["arm"] == arm]
        print(arm,len(group),*[round(mean(r[k] for r in group),4) for k in ("top3","hit","recall","ndcg")])


if __name__ == "__main__":
    from pathlib import Path
    benchmark(Path("data/xhs_fill"))

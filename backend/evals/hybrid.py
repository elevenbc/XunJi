"""Offline, same-corpus comparison. No LLM, network, guide collection or route APIs."""
import json
import math
import os
from pathlib import Path
from time import perf_counter
from collections import defaultdict
from unittest.mock import patch

import numpy as np
import torch
from app.knowledge_graph.city_graph import CityKnowledgeGraph
from app.knowledge_graph.hybrid import Ranker
from app.knowledge_graph.retriever import retrieve_city_subgraph, route_neighbors
from app.knowledge_graph.vectors import encoder, documents
from app.planner.candidates import is_attraction_poi
from app.storage.knowledge_repository import KnowledgeRepository
from .legacy_rank import _score, _expand

CASES = Path(__file__).with_name("hybrid_cases.tsv")
CHECK = Path(__file__).with_name("hybrid_check.tsv")
PROBES = ["带孩子在室内看展", "想找个清静的地方走走", "适合约会的浪漫夜景", "不爬山，想轻松看水景",
          "喜欢历史文化和老建筑", "拍照好看又不太商业化", "适合老人慢慢逛", "周末去户外赏花散步",
          "喜欢科技和自然科普", "想在河边骑自行车"]


def dcg(flags):
    return sum(y / math.log2(i + 2) for i, y in enumerate(flags))


def measure(order, refs):
    flags = [int(k in refs) for k in order[:12]]
    return dict(hit=int(any(flags)), recall=sum(flags)/len(refs),
                ndcg=dcg(flags)/dcg([1]*min(len(refs), 12)))


def quantiles(values):
    return dict(zip(("p50", "p95"), np.percentile(values, [50, 95]).round(3).tolist()))


def means(rows):
    return {k: round(float(np.mean([r[k] for r in rows])), 5) for k in rows[0]}


def benchmark(repo, cases, model):
    times = []
    with patch.dict(os.environ, TRIPSTAR_EMBEDDING=model):
        for c, query, _ in [cases[0]] + cases:
            start = perf_counter()
            ctx = retrieve_city_subgraph(c, repository=repo, free_text=query)
            times.append((perf_counter()-start)*1000)
            expected = "bm25" if model == "off" else "bm25+" + model
            assert ctx.stats["retrieval"] == expected, ctx.stats
    return quantiles(times[1:])


def evaluate():
    repo = KnowledgeRepository(read_only=True)
    cases = [line.split("\t") for line in CASES.read_text(encoding="utf8").splitlines()]
    check = [line.split("\t") for line in CHECK.read_text(encoding="utf8").splitlines()]
    check_keys = {(city, q) for city, q, _ in check}
    by_city = defaultdict(dict)
    for city, q, refs in cases + check:
        assert q not in by_city[city]
        by_city[city][q] = set(refs.split("|"))
    metrics, probes, names = defaultdict(list), defaultdict(list), defaultdict(list)
    unseen, isolated = defaultdict(list), defaultdict(list)
    details, detours = [], []
    report = {"models": {}, "questions": len(cases), "extra_questions": len(check)}
    for model in ("qwen", "bge"):
        if torch.cuda.is_available():
            torch.cuda.reset_peak_memory_stats()
            base = torch.cuda.memory_allocated()
        enc = encoder(model)
        enc.encode(["查询预热"], query=True)
        report["models"][model] = {"device": enc.device, "version": enc.version,
            "incremental_peak_mib": round((torch.cuda.max_memory_allocated()-base)/2**20, 2)
            if torch.cuda.is_available() else None}
    for city, labelled in by_city.items():
        graph = CityKnowledgeGraph(city, repo)
        pois = {k:p for k,p in graph.pois.items() if is_attraction_poi(p["name"], p["category"])}
        ranker = Ranker(pois)
        degree = {k:graph.route_degree(k) for k in pois}
        targets = {p["name"]: k for k,p in pois.items()}
        def old(q):
            scores = {k:_score(p, degree[k], set(), q.casefold(), False) for k,p in pois.items()}
            return _expand(graph, sorted(pois, key=lambda k:(-scores[k],k)), 12)
        queries = [*labelled, *PROBES, *targets]
        dense = {}
        for model in report["models"]:
            matrix, _ = documents(repo.db_path, city, ranker.docs, model)
            dense[model] = encoder(model).encode(queries, query=True) @ matrix.T
        blank = set(ranker.rank("")[:12])
        previous = set(old(""))
        for i, q in enumerate(queries):
            ranks = {"legacy": old(q), "bm25": ranker.rank(q)}
            for m in dense:
                scores = dict(zip(pois, dense[m][i].tolist()))
                ranks[m] = ranker.rank(q, dense=scores, lexical=False)
                ranks["rrf60+" + m] = ranker.rank(q, dense=scores, tie_zero=False)
                ranks["bm25+" + m] = ranker.rank(q, dense=scores)
            if q in targets:
                for mode, order in ranks.items():
                    names[mode].append(dict(top1=int(order[0]==targets[q]), hit=int(targets[q] in order[:12])))
                continue
            if q in PROBES:
                for mode, order in ranks.items():
                    overlap = len(set(order[:12]) & (previous if mode=="legacy" else blank))
                    probes[mode].append(dict(same=int(overlap==12), overlap=overlap))
                continue
            refs = {targets[n] for n in labelled[q]}
            is_check = (city, q) in check_keys
            lone = {k for k in refs if not degree[k]}
            for mode, order in ranks.items():
                score = measure(order, refs)
                (unseen if is_check else metrics)[mode].append(score)
                if lone:
                    isolated[mode].append(measure(order, lone)["recall"])
                details.append(dict(city=city, query=q, extra=is_check, mode=mode, **score,
                                    results=[pois[k]["name"] for k in order[:12]]))
            order = ranks["bm25+qwen"]
            near = route_neighbors(graph, order, order[:12])
            control = order[12:12 + len(near)]
            def connected(k):
                return int(any(graph.graph.has_edge(k, x, "NEAR_BY") for x in order[:12]))
            detours.append(dict(count=len(near), control_near=sum(map(connected,control)),
                                graph_near=sum(map(connected,near)),
                                control_relevant=len(set(control)&refs), graph_relevant=len(set(near)&refs)))
        print(city, len(pois), flush=True)
    report.update(full_names=len(names["legacy"]), name_scores={k:means(v) for k,v in names.items()},
                  extra={k:means(v) for k,v in unseen.items()}, isolated_questions=len(isolated["legacy"]),
                  isolated_recall={k:round(float(np.mean(v)),5) for k,v in isolated.items()},
                  labelled={k:means(v) for k,v in metrics.items()}, probes={k:means(v) for k,v in probes.items()},
                  neighbors={k:sum(d[k] for d in detours) for k in detours[0]})
    report["warm_ms"] = {m:benchmark(repo, cases, m) for m in ("off","qwen","bge")}
    out = repo.db_path.parent
    (out/"hybrid-details.json").write_text(json.dumps(details, ensure_ascii=False, indent=2), encoding="utf8")
    (out/"hybrid-results.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    evaluate()

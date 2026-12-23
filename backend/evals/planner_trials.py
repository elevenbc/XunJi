"""Paired planner ablation on frozen Python sources. From backend run python -m evals.planner_trials."""
import argparse
import asyncio
from collections import Counter
from contextvars import ContextVar
from dataclasses import asdict
from datetime import date, timedelta
from hashlib import sha256
from importlib import import_module, util
import json
import os
from pathlib import Path
import sys

from loguru import logger
from app.knowledge_graph import vectors
from app.services.amap_service import AmapService
from .guide_planning import CASES, summarize
from .retrieval_arms import ARMS, matched_context

CURRENT = ContextVar("trial", default=None)


def load_version(root, label):
    """Keep model weights, secrets, rate limiter and DB paths outside experiment copies."""
    path = root / "versions" / ("M3" if label in ARMS else label) / "app"
    name = "planner_trial_" + label
    spec = util.spec_from_file_location(name, path / "__init__.py")
    package = util.module_from_spec(spec)
    sys.modules[name] = package
    spec.loader.exec_module(package)
    for shared in ("config", "storage.database", "knowledge_graph.vectors", "services.xhs_sign.sign_util"):
        sys.modules[name + "." + shared] = import_module("app." + shared)
    pipeline = import_module(name + ".planner.pipeline")
    xhs = import_module(name + ".services.xhs_service")
    amap = pipeline.AmapService
    amap._last_start, amap._gates, amap._guard = AmapService._last_start, AmapService._gates, AmapService._guard
    send = amap.request
    retrieve = pipeline.retrieve_city_subgraph

    async def counted(self, client, path, params):
        trial = CURRENT.get()
        if trial is not None:
            trial["maps"][path] += 1
        return await send(self, client, path, params)

    def local(city, keywords, language, evidence, *, repository):
        return xhs._merge_candidates("", {}, repository.list_pois(city), evidence)

    def trace(*args, **kwargs):
        context = matched_context(label, *args, **kwargs) if label in ARMS else retrieve(*args, **kwargs)
        if context.all_pois:
            CURRENT.get()["retrieval"].append(dict(
                city=context.city, mode=context.stats.get("retrieval"),
                required=[p["poi_key"] for p in context.required_pois],
                ranked=[p["poi_key"] for p in context.selected_pois],
                nearby=[p["poi_key"] for p in context.nearby_pois]))
        return context

    xhs.search_xhs_attractions = local
    pipeline.retrieve_city_subgraph = trace
    amap.request = counted
    return pipeline


async def run(args):
    logger.remove()
    os.environ.update(TRIPSTAR_EMBEDDING="qwen", ENABLE_USER_MEMORY="false")
    db = args.root / "final347.db"
    digest = sha256(db.read_bytes()).hexdigest()
    args.output.mkdir(exist_ok=True, parents=True)
    versions = {label: load_version(args.root, label) for label in args.arms}
    vectors.encoder("qwen").encode(["预热"], query=True)
    queue = asyncio.Queue()
    for rep in range(args.repeat):
        for i, case in enumerate(CASES):
            start = (i + rep) % len(args.arms)
            for label in args.arms[start:] + args.arms[:start]:
                queue.put_nowait((rep + 1, case, label))

    blocked = asyncio.Event()

    async def worker():
        while not blocked.is_set() and not queue.empty():
            rep, key, label = queue.get_nowait()
            path = args.output / f"{rep}-{key}-{label}.json"
            if args.retry_from:
                original = args.retry_from / path.name
                if not original.exists() or "error" not in json.loads(original.read_text("utf8")):
                    continue
            app = versions[label]
            city, days, query, *_ = CASES[key]
            req = app.TripRequest(city=city, travel_days=days, start_date=str(args.start),
                                  end_date=str(args.start + timedelta(days=days - 1)), free_text_input=query,
                                  transportation="自驾", accommodation="经济型酒店")
            request = req.model_dump(mode="json")
            if path.exists():
                old = json.loads(path.read_text("utf8"))
                assert old["request"] == request and old["db"] == digest
                continue
            repo = app.KnowledgeRepository(db, read_only=True)
            planner = app.DomesticTripPlanner(knowledge_repository=repo)
            row = dict(rep=rep, case=key, arm=label, model=planner.llm.model, request=request,
                       db=digest, retrieval=[], maps=Counter())
            token = CURRENT.set(row)
            print("start", path.stem, flush=True)
            try:
                plan = await planner.plan_trip(req.model_copy(deep=True))
                row["summary"] = summarize(plan, req, CASES[key])
                row["plan"] = plan.model_dump(mode="json")
            except Exception as exc:
                row["error"] = type(exc).__name__
                row["http_status"] = getattr(exc, "status_code", None)
                if row["http_status"] in {401, 402, 403, 429} or row["error"] in {
                    "AuthenticationError", "PermissionDeniedError", "RateLimitError"
                }:
                    blocked.set()
            finally:
                CURRENT.reset(token)
            row["metrics"] = asdict(planner.last_metrics) if planner.last_metrics else {}
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(row, ensure_ascii=False, indent=2), encoding="utf8")
            tmp.replace(path)
            print("end", path.stem, row.get("error", "ok"), row["metrics"].get("total_ms"),
                  row["metrics"].get("retrieval_modes", {}).get(city), sum(row["maps"].values()), flush=True)


    await asyncio.gather(*(worker() for _ in range(args.workers)))
    assert digest == sha256(db.read_bytes()).hexdigest()
    if blocked.is_set():
        raise RuntimeError("Provider declined the request. Remaining trials paused.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("data/xhs_fill"))
    parser.add_argument("--output", type=Path, default=Path("data/xhs_fill/planner-trials"))
    parser.add_argument("--arms", nargs="+", choices=["M0", "M1", "M2", "M3", *ARMS], default=["M0", "M1", "M2", "M3"])
    parser.add_argument("--retry-from", type=Path)
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--workers", type=int, choices=[1, 2], default=2)
    parser.add_argument("--start", type=date.fromisoformat, default=date(2026, 12, 23))
    asyncio.run(run(parser.parse_args()))

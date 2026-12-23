"""Paired full-planner trials. Uses configured live LLM and Amap with read-only local guide snapshots."""
import argparse
import asyncio
from dataclasses import asdict
from datetime import date, timedelta
import json
import os
from pathlib import Path
from unittest.mock import patch

from loguru import logger
from app.knowledge_graph.vectors import encoder
from app.models.schemas import TripRequest, TripPlan
from app.planner.pipeline import DomesticTripPlanner
from app.knowledge_graph.retriever import retrieve_city_subgraph
from app.services import xhs_service
from app.storage.knowledge_repository import KnowledgeRepository
from .legacy_context import retrieve_city_subgraph as legacy_context

# Each scenario has a required stop, a forbidden stop and an unprompted target for the activity.
CASES = {
    "xinjiang": ("新疆", 3, "乌鲁木齐出发并返回，只去乌鲁木齐和吐鲁番。必去交河故城，不去喀什。想看古代地下引水工程和火红色的山体地貌。",
                 "交河故城", "喀什", "坎儿井"),
    "beijing": ("北京", 2, "一定要去故宫博物院，不去八达岭长城。傍晚想逛热闹的步行街吃小吃，每天尽量少折返。",
                "故宫", "八达岭", "王府井"),
    "guangxi": ("广西", 3, "只在南宁和崇左游玩，必去青秀山，不去桂林。想乘竹筏看黑水河两岸峰林倒影，也想轻松散步看植物。",
                "青秀山", "桂林", "峒那屿湾"),
    "yunnan": ("云南", 3, "从西双版纳出发，必去景洪的星光夜市，不去丽江。想去普洱的古茶林徒步，在古寨里喝茶。",
               "星光夜市", "丽江", "景迈山"),
    "shanghai": ("上海", 2, "一定要去外滩，不去迪士尼。带孩子看海洋生物，想逛室内场馆。",
                 "外滩", "迪士尼", "水族馆|海昌"),
    "chengdu": ("成都", 2, "必去武侯祠，不去青城山。希望参观古代酿酒遗址，了解白酒工艺。",
                "武侯祠", "青城山", "水井坊"),
}


def local_guides(city, keywords, language, evidence, *, repository):
    # Use the application's local fallback; no live crawling or writes during trials.
    return xhs_service._merge_candidates("", {}, repository.list_pois(city), evidence)


def summarize(plan, request, case):
    _, days, _, required, forbidden, target = case
    stops = [s for day in plan.days for s in day.attractions]
    labels = [s.name_zh or s.name for s in stops]
    text = "|".join(labels)
    travel = [d.timeline.travel_minutes if d.timeline else None for d in plan.days]
    return dict(stops=labels, days=len(plan.days), dates_complete=(
        [d.date for d in plan.days] == [(date.fromisoformat(request.start_date) + timedelta(days=i)).isoformat()
                                         for i in range(days)]),
        required=required in text, excluded_absent=forbidden not in text,
        activity_target=any(x in text for x in target.split("|")),
        with_source=sum(bool(s.sources) for s in stops),
        with_xhs=sum(any(src.kind == "xhs" for src in s.sources) for s in stops),
        duplicate_count=len(labels)-len(set(labels)), travel_minutes=travel,
        timeline=[d.timeline.status if d.timeline else None for d in plan.days],
        estimated_budget=plan.budget.total if plan.budget else None)


async def run(args):
    cases = [CASES[key] for key in args.cases]
    output = args.output
    output.mkdir(parents=True, exist_ok=True)
    snapshots = {k:KnowledgeRepository(getattr(args, k), read_only=True) for k in ("before", "after")}
    snapshots["legacy"] = snapshots["after"]
    for repo in snapshots.values():
        assert repo.db_path.is_file()
    encoder("qwen").encode(["预热"], query=True)
    with patch.object(xhs_service, "search_xhs_attractions", local_guides), patch.dict(
            os.environ, TRIPSTAR_EMBEDDING="qwen"):
        for i, case in enumerate(cases):
            city, days, query, *_ = case
            req = TripRequest(city=city, travel_days=days, start_date=str(args.start),
                              end_date=str(args.start+timedelta(days=days-1)), free_text_input=query,
                              transportation="自驾", accommodation="经济型酒店")
            arms = args.arms.split(",")
            for label in arms[i % len(arms):] + arms[:i % len(arms)]:
                path = output / f"{args.cases[i]}-{label}.json"
                if path.exists():
                    saved = json.loads(path.read_text(encoding="utf8"))
                    if saved["request"] != req.model_dump(mode="json") or "plan" not in saved:
                        raise FileExistsError(path)
                    continue
                planner = DomesticTripPlanner(knowledge_repository=snapshots[label])
                row = dict(snapshot=label, request=req.model_dump(mode="json"), model=planner.llm.model,
                           database=snapshots[label].db_path.name, retrieval=[])
                print("start", city, label, flush=True)
                try:
                    recall = legacy_context if label == "legacy" else retrieve_city_subgraph

                    def trace(*positional, **kwargs):
                        context = recall(*positional, **kwargs)
                        if context.all_pois:
                            row["retrieval"].append(dict(
                                city=context.city, mode=context.stats.get("retrieval"),
                                required=[p["poi_key"] for p in context.required_pois],
                                ranked=[p["poi_key"] for p in context.selected_pois],
                                nearby=[p["poi_key"] for p in context.nearby_pois]))
                        return context

                    with patch("app.planner.pipeline.retrieve_city_subgraph", trace):
                        plan = await planner.plan_trip(req.model_copy(deep=True))
                    assert isinstance(plan, TripPlan)
                    row["summary"] = summarize(plan, req, case)
                    row["plan"] = plan.model_dump(mode="json")
                except Exception as exc:
                    row["error"] = type(exc).__name__
                metrics = planner.last_metrics
                row["metrics"] = asdict(metrics) if metrics else {}
                path.write_text(json.dumps(row, ensure_ascii=False, indent=2), encoding="utf8")
                print(label, row.get("summary") or row.get("error"), row["metrics"].get("retrieval_modes"),
                      flush=True)
                if row.get("error") in ("AuthenticationError", "RateLimitError", "PermissionDeniedError"):
                    raise RuntimeError(row["error"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--before", type=Path, required=True)
    parser.add_argument("--after", type=Path, required=True)
    parser.add_argument("--start", type=date.fromisoformat, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--arms", default="before,after,legacy", choices=[
        "before,after,legacy", "before,after", "after,legacy", "before", "after", "legacy"])
    parser.add_argument("cases", nargs="+", choices=CASES)
    logger.remove()
    asyncio.run(run(parser.parse_args()))

"""Replay previous responses without a model client. Run from backend via python -m evals.flex_replay."""
import argparse
import asyncio
from collections import Counter
import csv
from dataclasses import asdict
from hashlib import sha256
from importlib import import_module
import json
import os
from pathlib import Path
import shutil
from time import perf_counter
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from loguru import logger
from app.services.amap_service import AmapService
from app.services.llm_service import LLMResponse
from .boundary_replay import ROOT, OUT, paired, stats
from .boundary_trials import CASES_LIVE, digest, save
from .guide_planning import CASES, summarize
from .planner_trials import load_version, CURRENT

TARGET = ROOT / "flex-review"
# Both map fixture sets were captured on this China-local date. "Today" must
# never acquire the replay machine's date when a cached POI lacks a timestamp.
MAP_SNAPSHOT_DATE = "2026-12-22"
# Hypothetical choices made in the workbench. Never mix them into the original request scores.
CHOICES = {
    "shanghai": ("上海虹桥站", "上海虹桥站"),
    "xinjiang": ("乌鲁木齐天山国际机场", "乌鲁木齐站北广场"),
    "yunnan": ("西双版纳嘎洒国际机场", "西双版纳嘎洒国际机场"),
}
CHANGES = (
    "models/schemas.py", "planner/intent.py", "planner/trip_access.py", "planner/pipeline.py", "planner/assembler.py",
    "planner/prompts.py", "planner/review.py", "planner/supervisor.py", "planner/response_parser.py",
    "services/domestic_trip_service.py", "services/endpoints.py", "services/opening_hours.py",
    "services/timeline.py", "services/amap_service.py", "services/geo.py", "services/llm_service.py",
    "planner/grounded.py", "planner/skeleton.py", "planner/visit_constraints.py", "planner/route_optimizer.py",
)


def read(path):
    return json.loads(path.read_text("utf8"))


def package(label):
    return import_module("planner_trial_" + label + ".planner.review")


def prepare():
    # The earlier controlled trial used M3 upstream modules. Never overwrite its snapshot.
    src = ROOT / "versions/Boundary/app"
    dest = ROOT / "versions/Flex/app"
    if not (src / "services/endpoints.py").exists():
        raise RuntimeError("Missing previous Boundary release")
    for path in src.rglob("*.py"):
        target = dest / path.relative_to(src)
        target.parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(path, target)
    for rel in CHANGES:
        shutil.copyfile(Path("app") / rel, dest / rel)


class RecordedModel:
    provider = "openai-compatible"
    model = "deepseek-v4-flash"

    def __init__(self, case):
        self.case, self.keys = case, []

    async def ainvoke(self, messages, **kwargs):
        index = len(self.keys)
        if index >= 2:
            raise RuntimeError("No extra generation permitted")
        key = digest([self.model, messages])
        row = read(OUT / f"response-{self.case}-{index}.json")
        if key != row["key"]:
            raise RuntimeError(f"Prompt mismatch {self.case} {index}")
        self.keys.append(key)
        return LLMResponse(content=row["content"], model=self.model)


class Fixtures:
    def __init__(self):
        self.count = Counter()
        self.missing = {}
        self.allow_maps = False
        self.online = AmapService.request
        self.locks = {}

    def attach(self, cls):
        async def request(client_self, client, path, params):
            key = digest([path, params])
            async with self.locks.setdefault(key, asyncio.Lock()):
                target = TARGET / "maps" / (key + ".json")
                for f in (OUT / "map-responses" / target.name, target):
                    if f.exists():
                        self.count["cached"] += 1
                        data = read(f)
                        for poi in data.get("pois") or []:
                            if isinstance(poi, dict) and poi.get("business"):
                                poi.setdefault("_hours_fetched", MAP_SNAPSHOT_DATE + "T00:00:00+08:00")
                        return data
                if self.allow_maps and self.count["extra"] < 50:
                    self.count["extra"] += 1
                    data = await self.online(client_self, client, path, params)
                    if data:
                        save(target, data)
                        return data
                self.missing[key] = path
                self.count["missing"] += 1
                return {}
        cls.request = request


def verifier(module):
    client = module.DomesticMapClient()
    client.hours_cache = None
    return client


def write_csv(name, rows):
    with (TARGET / name).open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)


def offline_hours(runs, versions):
    rows = []
    for run in runs:
        versions_days = {}
        for label, mod in versions.items():
            review = package(label)
            versions_days[label] = []
            for d in mod.TripPlan.model_validate(run["plan"]).days:
                results = [review.windows_for(d, j) for j in range(len(d.attractions))]
                versions_days[label].append(sum(x is None for x in results))
        for i,(old,new) in enumerate(zip(*versions_days.values(), strict=True)):
            rows.append(dict(arm=run["arm"], case=run["case"], rep=run["rep"], day=i+1, old=old, new=new))
    write_csv("hours.csv", rows)
    print("hours", len(rows), [(sum(r[k] for r in rows), sum(r[k]>0 for r in rows)) for k in ("old","new")])
    return {label: dict(days=len(rows), missing=sum(r[k] > 0 for r in rows),
                        unknown_stops=sum(r[k] for r in rows))
            for label, k in zip(versions, ("old", "new"), strict=True)}


async def review_fixed(run, label, module):
    plan = module.TripPlan.model_validate(run["plan"])
    if label == "Flex":
        # Hold original endpoints fixed to isolate the resolver and the scheduler.
        # These are historical unedited planner outputs, not user-edited plans.
        draft = plan.model_copy(deep=True)
        module.apply_trip_access(draft, module.TripRequest.model_validate(run["request"]),
                                 SimpleNamespace(**plan.planning_brief))
        for before, configured in zip(plan.days, draft.days):
            before.flexible_start = configured.flexible_start
    state = package(label).PlanningState(plan, perf_counter()+120)
    supervisor = import_module("planner_trial_" + label + ".planner.supervisor")
    async with verifier(module) as client:
        final = await supervisor.Supervisor().run(state, client)
    return dict(plan=final.model_dump(mode="json"), changes=state.changes, stop=state.stop_reason)


async def e2e(run, label, module):
    case = run["case"]
    db = ROOT / "final347.db"
    assert run["db"] == sha256(db.read_bytes()).hexdigest()
    request = module.TripRequest.model_validate(run["request"])
    llm = RecordedModel(case)
    planner = module.DomesticTripPlanner(llm=llm, knowledge_repository=module.KnowledgeRepository(db, read_only=True),
                                          verification_factory=lambda: verifier(module))
    result = dict(case=case, retrieval=[], maps=Counter(), db=run["db"], keys=llm.keys)
    token = CURRENT.set(result)
    try:
        plan = await planner.plan_trip(request)
    finally:
        CURRENT.reset(token)
    result.update(plan=plan.model_dump(mode="json"), metrics=asdict(planner.last_metrics),
                  summary=summarize(plan, request, CASES[case]))
    assert len(llm.keys) == 2
    previous = read(OUT / f"final-{case}-new.json")
    assert result["metrics"]["draft_ids"] == previous["metrics"]["draft_ids"]
    return result


async def selected(row, label, module):
    plan = module.TripPlan.model_validate(row["plan"])
    first, last = plan.days[0], plan.days[-1]
    first.start_anchor, last.end_anchor = CHOICES[row["case"]]
    first.transfer_info = last.transfer_info = ""
    if label == "Flex":
        first.start_source = last.end_source = "edited"
    service = import_module("planner_trial_" + label + ".services.domestic_trip_service")
    async with verifier(module) as maps:
        for i in sorted({0, len(plan.days)-1}):
            plan = await service.check_days(plan, [i], maps)
    return dict(case=row["case"], plan=plan.model_dump(mode="json"))


def measure(plan):
    result = Counter()
    for d in plan.days:
        result.update(stats(d))
        result.update(days=1, stops=len(d.attractions), wait=sum(d.wait_before.values()),
                      long_wait=sum(t>30 for t in d.wait_before.values()),
                      passed=int(d.timeline.status=="PASS"))
    return result


async def main(args):
    logger.remove()
    os.environ.update(TRIPSTAR_EMBEDDING="qwen", ENABLE_USER_MEMORY="false", HF_HUB_OFFLINE="1")
    (TARGET / "maps").mkdir(exist_ok=True, parents=True)
    prepare()
    versions = {label: load_version(ROOT, label) for label in ("Boundary","Flex")}
    fixtures = Fixtures()
    for module in versions.values():
        fixtures.attach(module.AmapService)
    runs = paired()
    groups = {"hours": offline_hours(runs, versions)}
    keys = set()
    rows = []
    for group in ("fixed", "e2e", "selected"):
        if group == "e2e":
            from app.knowledge_graph.vectors import encoder
            encoder("qwen").encode(["预热"],query=True)
        fixtures.allow_maps = args.fill_maps
        totals = {key:Counter() for key in versions}
        for run in runs:
            if run["arm"] != "M3":
                continue
            if group != "fixed" and (run["case"] not in CASES_LIVE or run["rep"] != 1):
                continue
            key = f"{run['case']}-{run['rep']}"
            results = {}
            for label, module in versions.items():
                if group == "fixed":
                    row = await review_fixed(run, label, module)
                elif group == "e2e":
                    row = await e2e(run, label, module)
                    keys.update(row["keys"])
                else:
                    row = await selected(read(TARGET / f"e2e-{key}-{label}.json"),label,module)
                save(TARGET / f"{group}-{key}-{label}.json", row)
                plan = module.TripPlan.model_validate(row["plan"])
                results[label] = plan
                totals[label].update(measure(plan))
            old, new = results.values()
            for left, right in zip(old.days, new.days, strict=True):
                assert left.date == right.date
                assert sorted((s.name,s.visit_duration) for s in left.attractions) == sorted(
                    (s.name,s.visit_duration) for s in right.attractions)
                item = dict(group=group, sample=key, day=left.day_index+1)
                for title, d in [("old",left),("new",right)]:
                    item.update({title+"_"+k:v for k,v in stats(d).items()})
                    item[title+"_start"] = d.start_time
                    item[title+"_wait"] = sum(d.wait_before.values())
                    item[title+"_minutes"] = d.timeline.travel_minutes
                    item[title+"_status"] = d.timeline.status
                    item[title+"_origin"] = d.timeline.origin.reason
                    item[title+"_end"] = d.timeline.destination.reason
                rows.append(item)
        groups[group] = totals
        print(group, totals, fixtures.count, flush=True)
    if len(keys) != 2 * len(CASES_LIVE) or any(
        groups[name]["Flex"]["days"] != expected
        for name, expected in (("hours", 112), ("fixed", 28), ("e2e", 8), ("selected", 8))
    ):
        raise RuntimeError("Missing samples or recorded replies in the paired evaluation")
    write_csv("comparison.csv", rows)
    save(TARGET / "summary.json", dict(groups=groups, recorded_replies=len(keys),
         maps=fixtures.count, missing=fixtures.missing, map_snapshot_date=MAP_SNAPSHOT_DATE,
         paid_calls=0, offline=not args.fill_maps,
         map_fixtures_added=len(list((TARGET / "maps").glob("*.json")))))
    print("fixture gaps", Counter(fixtures.missing.values()))
    if fixtures.missing:
        raise RuntimeError("Incomplete map fixtures, do not interpret this run")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fill-maps", action="store_true", help="Fetch only missing public map fixtures before offline replay")
    args = parser.parse_args()
    if args.fill_maps:
        asyncio.run(main(args))
    else:
        with patch.object(httpx.Client, "send", side_effect=RuntimeError("Offline replay")) as sync, \
             patch.object(httpx.AsyncClient, "send", side_effect=RuntimeError("Offline replay")) as async_send:
            asyncio.run(main(args))
            sync.assert_not_called()
            async_send.assert_not_called()

"""Paired map-only replay; --live additionally opts into three budgeted DeepSeek cases."""
import argparse
import asyncio
from collections import Counter
from dataclasses import asdict
from hashlib import sha256
from importlib import import_module
import json
import os
from pathlib import Path
import shutil
from time import perf_counter, sleep

from loguru import logger
from app.planner import pipeline
from app.services import xhs_service
from app.services.amap_service import AmapService
from app.services.llm_service import LLMResponse, get_llm
from .boundary_replay import ROOT, OUT, paired, stats
from .guide_planning import CASES, local_guides, summarize
from .planner_trials import load_version

CASES_LIVE = ("xinjiang", "shanghai", "yunnan")


def digest(obj):
    return sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def save(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf8")
    for attempt in range(6):
        try:
            tmp.replace(path)
            return
        except PermissionError:
            if attempt == 5:
                raise
            sleep(0.05 * 2**attempt)


def paired_version():
    # The workspace already differs from M3 in POI classification and ordering.
    # Isolate the boundary changes on the same upstream release in both arms.
    src = ROOT / "versions" / "M3" / "app"
    dest = ROOT / "versions" / "Boundary" / "app"
    for path in src.rglob("*.py"):
        target = dest / path.relative_to(src)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
    for path in ("models/schemas.py", "planner/review.py", "planner/supervisor.py",
                 "services/domestic_trip_service.py", "services/endpoints.py", "services/hours_cache.py",
                 "services/timeline.py", "services/opening_hours.py"):
        shutil.copyfile(Path("app") / path, dest / path)
    return load_version(ROOT, "Boundary")


def shared_maps(old):
    # API keys are injected downstream. Only hashed query identifiers are stored.
    original = AmapService.request
    folder = OUT / "map-responses"
    folder.mkdir(exist_ok=True)
    locks = {}
    counts = Counter()

    async def request(self, client, path, params):
        key = digest([path, params])
        async with locks.setdefault(key, asyncio.Lock()):
            target = folder / (key + ".json")
            if target.exists():
                counts["reused"] += 1
                return json.loads(target.read_text("utf8"))
            counts["fetched"] += 1
            data = await original(self, client, path, params)
            save(target, data)
            return data

    old.AmapService.request = AmapService.request = request
    return counts


def verifier():
    client = pipeline.DomesticMapClient()
    client.hours_cache = None  # Share only the isolated Amap fixture store across arms.
    return client


async def fixed(old, counts):
    old_review = import_module("planner_trial_M3.planner.review")
    old_supervisor = import_module("planner_trial_M3.planner.supervisor")
    from app.planner import review, supervisor
    for run in paired():
        if run["arm"] != "M3":
            continue
        for label, module, check, control in [("base", old, old_review, old_supervisor),
                                               ("new", pipeline, review, supervisor)]:
            target = OUT / f"fixed-{run['rep']}-{run['case']}-{label}.json"
            if label == "base" and target.exists():
                continue
            draft = module.TripPlan.model_validate(run["plan"])
            state = check.PlanningState(draft, perf_counter()+120)
            async with (verifier() if label == "new" else module.DomesticMapClient()) as client:
                plan = await control.Supervisor().run(state, client)
            save(target, dict(plan=plan.model_dump(mode="json"), changes=state.changes, stop=state.stop_reason))
            print(target.stem, state.stop_reason, counts, flush=True)


def summary(prefix):
    from app.models.schemas import TripPlan
    for label in ("base", "new"):
        total = Counter()
        for path in sorted(OUT.glob(f"{prefix}-*-{label}.json")):
            row = json.loads(path.read_text("utf8"))
            if "plan" not in row:
                print(path.name, row.get("error"))
                continue
            plan = TripPlan.model_validate(row["plan"])
            total.update(dict(days=len(plan.days), stops=sum(len(d.attractions) for d in plan.days)))
            for d in plan.days:
                total.update(stats(d))
                total["pass"] += d.timeline.status == "PASS"
            print(path.stem, sum(stats(d)["full"] for d in plan.days), sum(stats(d)["missing"] for d in plan.days),
                  sum(stats(d)["hard"] for d in plan.days), row.get("changes", []))
        print(prefix, label, dict(total))


class PairedModel:
    """One paid skeleton and one paid draft per scenario. Refuse any other uncached call."""
    provider = "openai-compatible"

    def __init__(self, case, paid, control):
        self.control = control
        self.backend = get_llm()
        self.model = self.backend.model
        if self.model != "deepseek-v4-flash":
            raise RuntimeError("Unexpected trial model")
        self.case, self.paid = case, paid
        self.keys = []

    async def ainvoke(self, messages, **options):
        idx = len(self.keys)
        if idx >= 2:
            raise RuntimeError("No additional generation budget")
        key = digest([self.model, messages])
        self.keys.append(key)
        if self.paid:
            self.control.append(key)
        elif idx >= len(self.control) or self.control[idx] != key:
            raise RuntimeError("Different prompt across arms")
        file = OUT / f"response-{self.case}-{idx}.json"
        if file.exists():
            record = json.loads(file.read_text("utf8"))
            # Cached pairs must match each other in this run. Keep the original provider hash for auditing.
            return LLMResponse(content=record["content"], model=self.model)
        if not self.paid or self.backend is None:
            raise RuntimeError("No paired response")
        # The usage ledger survives restarts, including interrupted/unknown-billing requests.
        ledger = OUT / "usage.json"
        records = json.loads(ledger.read_text("utf8")) if ledger.exists() else []
        limit = (1600, 4000)[idx]
        # Count every charge against the token cap and permit at most one interrupted write.
        if (len(records) >= 7 or sum(not r.get("write_failed") for r in records) >= 6
                or any(not r.get("total") for r in records)):
            raise RuntimeError("Stopped on unknown cost or request cap")
        used = sum(r["total"] for r in records)
        reserve = sum(len(m["content"].encode("utf8")) for m in messages) + 256
        if used + reserve + limit > 68000:
            raise RuntimeError("Insufficient token budget")
        records.append(dict(case=self.case, index=idx, key=key, limit=limit))
        save(ledger, records)
        started = perf_counter()
        raw = await self.backend._async_client.chat.completions.create(
            messages=messages, model=self.model, temperature=0.2, max_tokens=limit,
            response_format={"type":"json_object"}, extra_body={"thinking":{"type":"disabled"}},
            timeout=options.get("timeout", 60))
        response = self.backend._response(raw, started, self.model)
        records[-1].update(total=response.total_tokens, prompt=response.prompt_tokens,
                           completion=response.completion_tokens, reason=response.finish_reason)
        save(file, dict(key=key, content=response.content))
        save(ledger, records)
        print("paid", self.case, idx, response.total_tokens, response.finish_reason, flush=True)
        return response


async def live(old, counts, *, replay=False):
    from app.knowledge_graph.vectors import encoder
    from .planner_trials import CURRENT
    db = ROOT / "final347.db"
    original = sha256(db.read_bytes()).hexdigest()
    encoder("qwen").encode(["预热"], query=True)
    xhs_service.search_xhs_attractions = local_guides
    updated = paired_version()
    updated.AmapService.request = AmapService.request
    def check_maps():
        client = updated.DomesticMapClient()
        client.hours_cache = None
        return client

    for case in CASES_LIVE:
        source = next(r for r in paired() if r["arm"] == "M3" and r["case"] == case)
        assert original == source["db"]
        control = []
        if not replay and all((OUT / f"live-{case}-{arm}.json").exists()
               and "plan" in json.loads((OUT / f"live-{case}-{arm}.json").read_text("utf8"))
               for arm in ("base", "new")):
            continue
        for label, module in [("base", old), ("new", updated)]:
            prefix = "final" if replay else "live"
            file = OUT / f"{prefix}-{case}-{label}.json"
            if file.exists():
                previous = json.loads(file.read_text("utf8"))
                if not file.with_suffix(".attempt").exists():
                    save(file.with_suffix(".attempt"), previous)
            print("start", file.stem, flush=True)
            llm = PairedModel(case, label == "base", control)
            if replay:
                llm.backend = None
            request = module.TripRequest.model_validate(source["request"])
            planner = module.DomesticTripPlanner(llm=llm,
                knowledge_repository=module.KnowledgeRepository(db, read_only=True),
                verification_factory=check_maps if label == "new" else module.DomesticMapClient)
            row = dict(case=case, arm=label, db=original, request=source["request"], model=llm.model,
                       keys=llm.keys, retrieval=[], maps=Counter())
            token = CURRENT.set(row)
            try:
                plan = await planner.plan_trip(request)
                row["plan"] = plan.model_dump(mode="json")
                row["summary"] = summarize(plan, request, CASES[case])
            except Exception as error:
                row["error"] = type(error).__name__
                row["status"] = getattr(error, "status_code", None)
                print(row["error"], row["status"], flush=True)
                if type(error) is RuntimeError:
                    print(str(error)[:60], flush=True)
            finally:
                CURRENT.reset(token)
            row["metrics"] = asdict(planner.last_metrics) if planner.last_metrics else {}
            if replay and "plan" in row:
                original_row = json.loads((OUT / f"live-{case}-{label}.json").read_text("utf8"))
                assert original_row["metrics"]["draft_ids"] == row["metrics"]["draft_ids"]
            if file.exists() and "plan" in previous:
                assert previous["summary"]["stops"] == row["summary"]["stops"]
            save(file, row)
            print("end", file.stem, counts, flush=True)
            if "error" in row:
                return
    assert original == sha256(db.read_bytes()).hexdigest()


async def main(args):
    logger.remove()
    os.environ.update(TRIPSTAR_EMBEDDING="qwen", ENABLE_USER_MEMORY="false")
    OUT.mkdir(exist_ok=True)
    old = load_version(ROOT, "M3")
    counts = shared_maps(old)
    if args.live or args.replay:
        await live(old, counts, replay=args.replay)
        summary("final" if args.replay else "live")
    else:
        await fixed(old, counts)
        summary("fixed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--live", action="store_true")
    group.add_argument("--replay", action="store_true", help="Only cached LLM outputs, no generation permitted")
    asyncio.run(main(parser.parse_args()))

"""P1-2. From backend: python -B -m evals.blind_acceptance [--live].

Only --live creates a batch, exclusively. Default mode recomputes CSVs offline.
"""
from __future__ import annotations

import argparse
import asyncio
import csv
from collections import Counter
from dataclasses import asdict
from datetime import date, datetime, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
from time import perf_counter
from unittest.mock import patch
from urllib.parse import urlsplit


BASE = Path(__file__).resolve().parents[1]
SOURCE = BASE / "data/xhs_fill/final347.db"
OUT = SOURCE.parent / "blind-acceptance"
VECTORS = SOURCE.with_name(SOURCE.name + ".vectors.sqlite3")
CHOICES = {"sichuan-open": "成都天府国际机场", "chengdu-open": "成都东站"}


def samples():
    from app.models.schemas import TripRequest

    def request(city, start, days, mode, tier, notes, origin="", destination=""):
        first = date(2026, 12, start)
        return TripRequest(city=city, start_date=str(first), end_date=str(first + timedelta(days=days-1)),
                           travel_days=days, transportation=mode, accommodation=tier, free_text_input=notes,
                           access=dict(mode="full", origin=origin, destination=destination or origin),
                           compare_routes=False, user_id="", preferences=[],
                           **(dict(scope="province", route_mode="regional_loop") if city == "四川" else {}))

    return {
        "hangzhou-hub": request("杭州", 26, 2, "自驾", "舒适型酒店",
                                "必去西湖，不去宋城；想安排室内博物馆或喝茶慢游，适合冬季周末。", "杭州东站"),
        "xian-hub": request("西安", 27, 3, "公共交通", "经济型酒店",
                            "必去秦始皇帝陵博物院，不去华山；想看历史博物馆，并安排傍晚逛大唐不夜城看夜景吃小吃。",
                            "西安咸阳国际机场", "西安北站"),
        "chongqing-hub": request("重庆", 26, 2, "公共交通", "经济型酒店",
                                 "必去洪崖洞，不去武隆；想走山城步道、傍晚看两江夜景、吃地道火锅。", "重庆北站"),
        "sichuan-open": request("四川", 27, 3, "自驾", "舒适型酒店",
                                "冬季想看川西雪山或自然风景，节奏别太赶，不去九寨沟。"),
        "chengdu-open": request("成都", 28, 2, "公共交通", "特色民宿",
                                "带长辈轻松逛，想清晨看大熊猫、下午在老茶馆喝茶，不去青城山。"),
    }


def now():
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def frozen():
    root = BASE.parent
    paths = [SOURCE, VECTORS, BASE / "data/app.db"]
    for folder in (BASE / "app", root / "frontend/src"):
        paths.extend(p for p in folder.rglob("*") if p.is_file() and "__pycache__" not in p.parts)
    return {p.relative_to(root).as_posix(): digest(p) if p.exists() else None for p in sorted(paths)}


def save(name, data):
    path = OUT / name
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf8")
    tmp.replace(path)


def read(name):
    return json.loads((OUT / name).read_text("utf8"))


def table(name, rows):
    if rows:
        with (OUT / name).open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)


class StopBatch(BaseException):
    """Pass through collectors which intentionally catch ordinary provider exceptions."""


def restricted(status, data):
    code = str(data.get("infocode", ""))
    message = str(data.get("info", "")) + str(data.get("error", ""))
    return (status in (402, 429) or code in {
        "10003", "10004", "10010", "10014", "10015", "10019", "10020", "10021",
        "10026", "10029", "10044", "10045", "40000", "40001", "40002", "40003",
    } or re.search(r"quota|balance|rate.?limit|over_limit|qps|余额|配额|超限|限流|欠费", message, re.I))


class Ledger:
    def __init__(self):
        self.calls = []
        self.stopped = None

    def stop(self, reason):
        self.stopped = self.stopped or reason
        raise StopBatch(self.stopped)

    def observe(self, send):
        async def measured(client, request, **kwargs):
            if self.stopped:
                raise StopBatch(self.stopped)
            host = request.url.host
            if host not in {"restapi.amap.com", "api.deepseek.com"}:
                self.stop("Unexpected provider")
            llm = host == "api.deepseek.com"
            if llm and self.phase != "raw":
                self.stop("LLM blocked during recheck")
            n = len(self.calls) + 1
            event = dict(seq=n, case=self.case, phase=self.phase, started=now(),
                         provider="deepseek" if llm else "amap", path=request.url.path)
            if llm:
                event["request_sha256"] = sha256(request.content).hexdigest()
            else:
                event["params"] = {k: v for k, v in request.url.params.items()
                                   if k.lower() not in {"key", "sig", "token"}}
            self.calls.append(event)
            save(f"http/{n:04}.json", event)
            start = perf_counter()
            try:
                response = await send(client, request, **kwargs)
                event["http"] = response.status_code
                if response.status_code in (402, 429):
                    self.stop(f"HTTP {response.status_code} #{n}")
                await response.aread()
                try:
                    data = response.json()
                except ValueError:
                    data = {"error": response.text[:1000]}
                if not isinstance(data, dict):
                    data = {}
                event["infocode"] = data.get("infocode")
                if restricted(response.status_code, data):
                    self.stop(f"Quota or rate limit #{n} code={event['infocode']}")
                if llm:
                    event["usage"] = data.get("usage")
                    event["model"] = data.get("model")
                    if data.get("choices"):
                        save(f"responses/{n:04}.json", data)
                else:
                    # No credentials, headers or URL in the evidence files.
                    save(f"responses/{n:04}.json", data)
                return response
            except BaseException as exc:
                event["error"] = type(exc).__name__
                raise
            finally:
                event["ms"] = round((perf_counter() - start) * 1000)
                save(f"http/{n:04}.json", event)
        return measured


def usage(calls):
    llm = [e for e in calls if e["provider"] == "deepseek"]
    maps = [e for e in calls if e["provider"] == "amap"]
    totals = {}
    for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
        values = [(e.get("usage") or {}).get(key) for e in llm]
        totals[key] = sum(values) if None not in values else None
    return dict(llm_calls=len(llm), **totals, amap_calls=len(maps),
                amap_paths=dict(Counter(e["path"] for e in maps)))


async def recheck(plan, label):
    from app.services.domestic_trip_service import DomesticMapClient, check_days, recalculate_budget

    draft = plan.model_copy(deep=True)
    for day, side in [(draft.days[0], "start"), (draft.days[-1], "end")]:
        setattr(day, side + "_anchor", label)
        setattr(day, side + "_source", "edited")
        day.transfer_info = ""
        day.timeline = None
        day.schedule_stale = True
        day.warnings = [w for w in day.warnings if w.code == "location_outlier"]
        for stop in day.attractions:
            stop.estimated_arrival = stop.estimated_departure = None
    async with DomesticMapClient() as client:
        result = await check_days(draft, [0, len(draft.days)-1], client)
    recalculate_budget(result)
    return result


async def live():
    import httpx
    from loguru import logger

    logger.remove()
    os.environ.update(ENABLE_USER_MEMORY="false", TRIPSTAR_EMBEDDING="qwen", HF_HUB_OFFLINE="1",
                      APP_DB_PATH=str(OUT / "isolated.db"))
    from app.knowledge_graph.vectors import encoder
    from app.planner.pipeline import DomesticTripPlanner, KnowledgeRepository
    from app.services.amap_service import get_amap_service
    from app.services.llm_service import get_llm
    from app.services import xhs_service
    from .guide_planning import local_guides

    if OUT.exists():
        raise SystemExit("Batch directory exists. Refusing to repeat live requests.")
    llm = get_llm()
    if not (urlsplit(llm.base_url).hostname == "api.deepseek.com" and llm.api_key
            and llm.model.startswith("deepseek") and get_amap_service().api_key):
        raise SystemExit("Check configured providers")
    if any(p.exists() and p.stat().st_size for p in (Path(str(SOURCE)+"-wal"), Path(str(VECTORS)+"-wal"))):
        raise SystemExit("Snapshot has uncheckpointed changes")
    before = frozen()
    cases = samples()
    encoder("qwen").encode(["预热"], query=True)
    OUT.mkdir()
    for sub in ("http", "responses"):
        (OUT / sub).mkdir()
    save("frozen-before.json", before)
    for path in (SOURCE, VECTORS):
        shutil.copyfile(path, OUT / path.name)
        if digest(path) != digest(OUT / path.name):
            raise SystemExit("Snapshot mismatch")
    repo = KnowledgeRepository(OUT / SOURCE.name, read_only=True)
    ledger = Ledger()
    manifest = dict(started=now(), model=llm.model, snapshot=digest(SOURCE), vectors=digest(VECTORS),
                    runner=digest(Path(__file__)), requests={k: v.model_dump(mode="json") for k, v in cases.items()},
                    choices=CHOICES, phases=[], stop=None)
    save("manifest.json", manifest)
    try:
        with patch.object(xhs_service, "search_xhs_attractions", local_guides), \
                patch.object(httpx.AsyncClient, "send", ledger.observe(httpx.AsyncClient.send)):
            for name, request in cases.items():
                planner = DomesticTripPlanner(llm=llm, knowledge_repository=repo)
                plan = None
                for phase in ("raw", "recheck"):
                    if phase == "recheck" and (name not in CHOICES or plan is None):
                        break
                    if ledger.stopped:
                        raise StopBatch(ledger.stopped)
                    ledger.case, ledger.phase = name, phase
                    row = dict(case=name, phase=phase, started=now())
                    manifest["phases"].append(row)
                    save("manifest.json", manifest)
                    print(name, phase, "start", now(), flush=True)
                    first = len(ledger.calls)
                    start = perf_counter()
                    try:
                        if phase == "raw":
                            plan = result = await planner.plan_trip(request)
                        else:
                            result = await recheck(plan, CHOICES[name])
                        save(f"{name}.{phase}.json", result.model_dump(mode="json"))
                        row["sha256"] = digest(OUT / f"{name}.{phase}.json")
                    except Exception as exc:
                        row["error"] = type(exc).__name__
                        row["status"] = getattr(exc, "status_code", None)
                        if restricted(row["status"], {"error": str(exc)}):
                            ledger.stop("Provider quota error")
                    finally:
                        row.update(ms=round(1000*(perf_counter()-start)), **usage(ledger.calls[first:]))
                        if phase == "raw" and planner.last_metrics:
                            save(f"{name}.metrics.json", asdict(planner.last_metrics))
                        save("manifest.json", manifest)
                        print(row, flush=True)
    except StopBatch as exc:
        manifest["stop"] = str(exc)
        print("STOP", str(exc), flush=True)
    finally:
        after = frozen()
        save("frozen-after.json", after)
        manifest.update(finished=now(), frozen_unchanged=before == after,
                        snapshot_copy_unchanged=digest(OUT / SOURCE.name) == manifest["snapshot"])
        save("manifest.json", manifest)
        save("usage.json", dict(**usage(ledger.calls), calls=ledger.calls))
        await llm._async_client.close()


def daily(name, phase, request, plan):
    from app.services.timeline import TIME_CONFLICTS

    first = date.fromisoformat(request["start_date"])
    days = plan.get("days", [])
    for i in range(max(request["travel_days"], len(days))):
        day = days[i] if i < len(days) else {}
        timeline = day.get("timeline") or {}
        visits = day.get("attractions", [])
        warnings = day.get("warnings", [])
        flags = Counter(w["code"] for w in warnings)
        waits = list(day.get("wait_before", {}).values())
        known = sum(a.get("travel_minutes") is not None for a in visits[1:])
        legs = max(0, len(visits)-1)
        full = (timeline.get("travel_minutes") is not None and known == legs
                and all(timeline.get(k) is not None for k in ("inbound_minutes", "outbound_minutes")))
        hard = bool(flags.keys() & TIME_CONFLICTS or timeline.get("status") == "FAIL_HARD")
        passed = full and timeline.get("status") == "PASS" and not (hard or flags["hours_unknown"])
        yield dict(case=name, phase=phase, day=i+1, date=day.get("date", str(first+timedelta(days=i))),
                   status=timeline.get("status", "MISSING"), full=int(full), known=known, legs=legs,
                   hard=int(hard), hours_days=int(bool(flags["hours_unknown"])), hours_stops=flags["hours_unknown"],
                   stops=len(visits), wait=sum(waits), long_wait=sum(w > 30 for w in waits),
                   description_time_unknown=flags["description_time_unknown"], passed=int(passed),
                   inbound=timeline.get("inbound_minutes"), outbound=timeline.get("outbound_minutes"),
                   travel=timeline.get("travel_minutes"), origin=timeline.get("origin"),
                   destination=timeline.get("destination"), hotel=day.get("hotel"),
                   visits=" | ".join(a["name"] for a in visits),
                   warnings=" | ".join(w["code"]+" "+w["message"] for w in warnings),
                   budget=plan.get("budget"))


def export():
    manifest = read("manifest.json")
    calls = read("usage.json")["calls"]
    # Keep the wire ledger unchanged. Cancellations carry no usage, even when
    # another invocation in the same order returned a billable response.
    model_calls = [c for c in calls if c["provider"] == "deepseek"]
    confirmed = [c for c in model_calls if c.get("usage")]
    save("confirmed-usage.json", dict(
        confirmed=usage(confirmed), attempted=len(model_calls),
        unknown=[c["seq"] for c in model_calls if not c.get("usage")],
        amap_calls=len(calls)-len(model_calls),
        amap_infocodes=dict(Counter(str(c.get("infocode")) for c in calls if c["provider"] == "amap")),
    ))
    rows, summaries = [], []
    for name, request in manifest["requests"].items():
        for phase in (("raw", "recheck") if name in manifest["choices"] else ("raw",)):
            entry = next((p for p in manifest["phases"] if (p["case"], p["phase"]) == (name, phase)), {})
            file = f"{name}.{phase}.json"
            if entry.get("sha256") and digest(OUT / file) != entry["sha256"]:
                raise ValueError("Output hash mismatch: " + file)
            plan = read(file) if entry.get("sha256") else {}
            subset = list(daily(name, phase, request, plan))
            events = [c for c in calls if (c["case"], c["phase"]) == (name, phase)]
            failure = entry.get("error") or manifest.get("stop") or "NO_RESULT"
            if phase == "recheck" and not entry and not manifest.get("stop"):
                failure = "NO_BASE_PLAN"
            if not plan:
                save(f"{name}.{phase}.failure.json", dict(
                    request=request, phase=phase, result=None, reason=failure, entry=entry,
                    calls=events, response_files=[f"responses/{c['seq']:04}.json" for c in events
                        if c["provider"] == "deepseek" and (OUT / f"responses/{c['seq']:04}.json").exists()]))
            for day in subset:
                day["error"] = failure if day["status"] == "MISSING" else ""
                if day["error"]:
                    for field in COUNT_FIELDS:
                        if field not in ("full", "passed"):
                            day[field] = None
            rows.extend(subset)
            budget = plan.get("budget") or {}
            responses = [c for c in events if c.get("usage")]
            summaries.append(dict(case=name, phase=phase, days=len(subset),
                                  error="" if plan else failure,
                                  missing=sum(d["status"] == "MISSING" for d in subset),
                                  **counts(subset), hotel_cost=budget.get("total_hotels"), total=budget.get("total"),
                                  ms=entry.get("ms"), **usage(events), usage_responses=len(responses),
                                  **{"confirmed_"+k: v for k, v in usage(responses).items() if k.endswith("_tokens")}))
    for row in rows:
        for key in ("origin", "destination", "hotel", "budget"):
            row[key] = json.dumps(row[key], ensure_ascii=False)
    table("days.csv", rows)
    table("summary.csv", summaries)
    a = [r for r in rows if r["case"] not in manifest["choices"]]
    b = [r for r in rows if r["case"] in manifest["choices"] and r["phase"] == "raw"]
    edited = [r for r in rows if r["phase"] == "recheck"]
    groups = {"A": a, "B_raw": b, "B_recheck": edited, "all_raw": a+b, "all_recheck": a+edited}
    table("groups.csv", [dict(group=k, days=len(v), missing=sum(r["status"] == "MISSING" for r in v),
                              **counts(v)) for k, v in groups.items()])


COUNT_FIELDS = ("full known legs hard hours_days hours_stops stops wait long_wait "
                "description_time_unknown passed").split()


def counts(rows):
    # "missing" always travels with observed counts. An entirely unobserved
    # group has blank event counts, never zero conflicts or zero unknown hours.
    result = {}
    for field in COUNT_FIELDS:
        values = [r[field] for r in rows if r[field] is not None]
        result[field] = sum(values) if values else None
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Start one paid batch in a fresh directory")
    if parser.parse_args().live:
        asyncio.run(live())
    export()

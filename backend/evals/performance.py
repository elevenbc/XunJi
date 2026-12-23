"""Offline paired benchmark. Run python -X utf8 -m evals.performance --runs 10."""
import argparse
import asyncio
import json
from collections import Counter
from math import ceil
from statistics import mean
from time import perf_counter
from types import SimpleNamespace
from unittest.mock import patch

from loguru import logger

from .runner import DomesticTripPlanner, FixtureMaps, FixtureModel, SCENARIOS, _isolated, xhs_service
from app.planner.comparison import Checkpoint, PendingChoice, clear_comparison, resume_comparison
from app.services import domestic_trip_service as domestic


class CountingMaps(FixtureMaps):
    def __init__(self, case):
        super().__init__(case)
        self.calls = Counter()

    async def aget_weather(self, city):
        self.calls["weather"] += 1
        return await super().aget_weather(city)

    async def asearch_poi(self, *args, **kwargs):
        self.calls["search"] += 1
        return await super().asearch_poi(*args, **kwargs)


class OfflineVerifier(domestic.DomesticMapClient):
    """Exercise the production cache keys and matching, replacing only network IO."""
    def __init__(self, maps):
        self.amap = maps
        self.hours_cache, self.hubs, self.place_ids = None, {}, {}
        self.checked_anchors = set()
        self.poi_cache, self.route_cache, self.anchors, self.hotel_cache = {}, {}, {}, {}

    async def __aexit__(self, *args):
        pass

    async def _get(self, path, params):
        self.amap.calls[path] += 1
        if path == "v5/place/text":
            stop = self.amap.stops[params["keywords"]]
            return {"pois": [{"id": self.amap.ids[stop.name], "name": stop.name,
                              "location": f"{stop.lon},{stop.lat}", "business": {"opentime_week": stop.hours}}]}
        if path == "v3/direction/walking":
            return {"route": {"paths": [{"duration": 300}]}}
        return {"route": {"transits": [{"duration": 1200}]}}


class PairedModel(FixtureModel):
    async def ainvoke(self, messages, **options):
        result = await super().ainvoke(messages, **options)
        if "前案的片区" in self.prompt:
            data = json.loads(result.content)
            a, b = data["days"][:2]
            a["attractions"], b["attractions"] = b["attractions"], a["attractions"]
            result.content = json.dumps(data, ensure_ascii=False)
        return result


async def measure(case, compare, repository):
    maps = CountingMaps(case)
    maps.seed(repository)
    planner = DomesticTripPlanner(PairedModel(case), maps, repository, verification_factory=lambda: OfflineVerifier(maps))
    request = case.request()
    request.compare_routes = compare
    checkpoint = Checkpoint(repository.db_path, case.id) if compare else None
    with (patch.object(xhs_service, "get_settings", return_value=SimpleNamespace(xhs_cookie="")),
          patch.object(domestic, "china_now", return_value="2026-10-01T09:00:00+08:00"),
          patch.object(xhs_service, "get_amap_service", return_value=maps),
          patch.object(xhs_service, "_fetch_notes", side_effect=AssertionError("unexpected XHS call"))):
        started = perf_counter()
        result = await planner.plan_trip(request, checkpoint=checkpoint)
        paused = perf_counter()
        if compare:
            if not isinstance(result, PendingChoice):
                raise AssertionError(f"{case.id}: expected two distinct checked routes")
            # Keep the same route as the control arm for semantic equivalence.
            result = await resume_comparison(checkpoint, "primary", None)
            await clear_comparison(checkpoint)
        finished = perf_counter()
    report = result.planning_report
    data = result.model_dump(exclude={"planning_report"})
    row = dict(ms=round(1000*(finished-started), 2), resume_ms=round(1000*(finished-paused), 2),
               calls=report.llm_calls, tokens=(report.comparison_tokens or report.tokens) or None,
               map_calls=sum(maps.calls.values()), weather=maps.calls["weather"],
               repairs=report.review_accepted, conflicts=report.conflicts, unknown=report.unverified)
    return row, data


def summarize(rows):
    def percentile(key, p):
        return sorted(row[key] for row in rows)[ceil(len(rows)*p)-1]
    return dict(samples=len(rows), p50_ms=percentile("ms", .5), p95_ms=percentile("ms", .95),
                p95_resume_ms=percentile("resume_ms", .95),
                **{"avg_"+k: round(mean(row[k] for row in rows), 2) if all(row[k] is not None for row in rows)
                   else None for k in ("calls", "tokens", "map_calls", "weather", "repairs", "conflicts", "unknown")})


async def benchmark(runs):
    if runs < 1:
        raise ValueError("runs must be positive")
    results = {"single": [], "compare": []}
    for i in range(runs+1):
        for case in SCENARIOS[1:3]:
            plans = []
            for arm in (reversed(results) if i % 2 else results):
                with _isolated() as repository:
                    row, plan = await measure(case, arm == "compare", repository)
                if i:
                    results[arm].append(row)
                plans.append(plan)
            if plans[0] != plans[1]:
                changed = [key for key in plans[0] if plans[0][key] != plans[1][key]]
                raise AssertionError(f"{case.id}: comparison changed primary plan {changed}")
    return {arm: summarize(rows) for arm, rows in results.items()}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=10)
    logger.remove()
    print(json.dumps(asyncio.run(benchmark(parser.parse_args().runs)), indent=2))

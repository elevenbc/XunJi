"""Make a per-trip audit of actual final schedules and retrieved POIs from guide_planning."""
from collections import Counter, defaultdict
import argparse
import csv
import json
from pathlib import Path
import statistics

from .guide_planning import CASES


def metrics(record, case, urls_by_map):
    s = record["summary"]
    m = record["metrics"]
    city, days, _, _, _, target = CASES[case]
    stops = [a for day in record["plan"]["days"] for a in day["attractions"]]
    ranked = [key for r in record["retrieval"] if r["city"] == city for key in r["ranked"]]
    ranks = [i for i, key in enumerate(ranked, 1) if any(name in key for name in target.split("|"))]
    enriched = []
    for stop in stops:
        urls = {src["url"] for src in stop["sources"]}
        if any(urls_by_map.get(url) in urls for url in urls if url in urls_by_map):
            enriched.append(stop["name_zh"] or stop["name"])
    return dict(
        city=city, mode=m["retrieval_modes"].get(city), days=days, dates=int(s["dates_complete"]),
        required=int(s["required"]), excluded=int(s["excluded_absent"]), target=int(s["activity_target"]),
        rank=min(ranks, default=None), stops=len(stops), sourced=s["with_source"], xhs=s["with_xhs"],
        new_pairs=len(enriched), duplicates=s["duplicate_count"],
        conflict_days=s["timeline"].count("FAIL_HARD"), warning_days=s["timeline"].count("WARN_UNVERIFIED"),
        missing_travel=sum(t is None for t in s["travel_minutes"]),
        missing_timeline=s["timeline"].count(None),
        no_stops=sum(not day["attractions"] for day in record["plan"]["days"]),
        unverified=m["review_unverified"], conflicts=m["review_conflicts"], budget=s["estimated_budget"],
        verified_legs=m["verified_legs"], seconds=round(m["total_ms"]/1000, 2), tokens=m["total_tokens"],
        new_stops="、".join(enriched), labels="、".join(s["stops"]))


def summarize(root, run):
    targets = json.loads((root / "targets.json").read_text(encoding="utf8"))
    amap = {p["poi_key"]: p["sources"][0]["url"] for p in targets}
    with (root / "coverage.csv").open(encoding="utf-8-sig") as stream:
        pairs = {amap[key]: note for key, _, note, *_ in list(csv.reader(stream))[1:] if note}
    rows = []
    grouped = defaultdict(list)
    for case in CASES:
        inputs = []
        for arm in ("before", "after", "legacy"):
            filename = f"{case}-{arm}.json"
            paths = [root / f"{prefix}-{run}" / filename for prefix in ("trials", "retry", "retry2")]
            records = [json.loads(p.read_text(encoding="utf8")) for p in paths if p.exists()]
            if not records or "plan" not in records[-1]:
                print("incomplete", case, arm)
                continue
            record = records[-1]
            inputs.append((record["request"], record["model"]))
            row = dict(arm=arm, retries=len(records)-1, **metrics(record, case, pairs))
            rows.append(row)
            grouped[arm].append(row)
        assert all(x == inputs[0] for x in inputs), case
    if not rows:
        return
    with (root / f"results-{run}.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    for label, group in grouped.items():
        counts = Counter()
        for row in group:
            counts.update({k: v for k,v in row.items() if type(v) is int and k not in ("rank", "budget")})
        print(label, len(group), dict(counts), "median(s)", statistics.median(r["seconds"] for r in group))
        print("target ranks", [r["rank"] for r in group], "modes", Counter(r["mode"] for r in group))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run")
    parser.add_argument("--root", type=Path, default=Path("data/xhs_fill"))
    args = parser.parse_args()
    summarize(args.root, args.run)

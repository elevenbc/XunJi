"""Score delivered schedules with a common rubric, independent of the live critic."""
import argparse
from collections import Counter
import csv
import json
from pathlib import Path
import re
from statistics import median

from .guide_planning import CASES

# Binary proxies from the request, independent of the retriever's expected POI string.
ACTIVITIES = {
    "beijing": (r"步行街|王府井|小吃街", r"小吃|小食|卤煮|爆肚|糖葫芦"),
    "shanghai": (r"水族|海洋世界|海洋馆|海洋生物|海底隧道",),
    "chengdu": (r"酒坊遗址|窖池|古酒窖|酿酒遗址|水井坊博物馆", r"发酵|蒸馏|酿造|酿酒工艺|制曲|酿制"),
    "xinjiang": (r"坎儿井|地下引水", r"火焰山|红色山体"),
    "guangxi": (r"竹筏|乘筏|撑筏", r"黑水河|峒那屿湾", r"植物|园林|花木|雨林"),
    "yunnan": (r"茶林|茶山", r"步行|徒步|步道|慢走", r"古寨|村寨", r"喝茶|喝早茶|品茶|茶室|饮茶|喝一泡|试茶"),
}


def score(d):
    key, label = d["case"], d["arm"]
    city, days, _, _, _, target = CASES[key]
    m = d["metrics"]
    ranked = [p.partition(":")[2] for x in d["retrieval"] if x["city"] == city for p in x["ranked"]]
    records = m.get("candidate_trace", [])
    out = dict(group=label, rep=d["rep"], case=key, city=city, success=int("plan" in d),
               error=d.get("error", ""), seconds=round(m.get("total_ms", 0)/1000, 2),
               tokens=m.get("total_tokens", 0), calls=m.get("llm_calls", 0), maps=sum(d["maps"].values()),
               mode=m.get("retrieval_modes", {}).get(city, ""),
               top3=int(any(t in p for t in target.split("|") for p in ranked[:3])))
    if "plan" not in d:
        return out
    ds = d["plan"]["days"]
    s = d["summary"]
    stops = [a for day in ds for a in day["attractions"]]
    warnings = [{w["code"] for w in day["warnings"]} for day in ds]
    text = "，".join(a["name"] + "，" + a["description"] for a in stops)
    text = "，".join(x for x in re.split(r"[，。；,;]", text) if not re.search(
        r"避免|不去|不安排|不乘|取消|放弃|未能|无法|未安排|不建议", x))
    matches = [int(bool(re.search(p, text))) for p in ACTIVITIES[key]]
    evening = [a for a in stops if re.search(ACTIVITIES["beijing"][0], a["name"])]
    interval = [a["estimated_arrival"] for a in evening if a["estimated_arrival"]]
    period = any("16:30" <= at < "20:00" for at in interval)
    strict = all(matches) and (key != "beijing" or period)
    statuses = s["timeline"]
    known = lambda v: v is not None
    valid = all(t == "PASS" for t in statuses) and not m["review_conflicts"]
    out.update(
        dates=int(s["dates_complete"]), required=int(s["required"]), excluded=int(s["excluded_absent"]),
        activity_name=int(s["activity_target"]), experience=int(all(matches)), timed=int(strict),
        evening=int(period) if key == "beijing" else None,
        street_time=("/".join(interval) or "待核" if evening else "未排") if key == "beijing" else "",
        stops=len(stops), xhs=s["with_xhs"], duplicates=s["duplicate_count"],
        facilities=sum(bool(re.search(r"服务区|加油站|停车场|收费站", a["name"])) for a in stops),
        arrivals=sum(known(a["estimated_arrival"]) for a in stops),
        date_count=days, pass_days=statuses.count("PASS"), hard_days=statuses.count("FAIL_HARD"),
        pending=statuses.count("WARN_UNVERIFIED"), all_pass=int(valid),
        conflicts=m["review_conflicts"], endpoint=sum("endpoint_unknown" in w for w in warnings),
        legs=sum("travel_unknown" in w for w in warnings), hours=sum("hours_unknown" in w for w in warnings),
        opening_conflicts=sum(bool(w & {"outside_hours","closed_day","insufficient_visit_time"}) for w in warnings),
        preference=sum("preference_window" in w for w in warnings),
        description=sum("description_time_unknown" in w for w in warnings),
        travel=sum(known(v) for v in s["travel_minutes"]),
        excessive=sum((v or 0)>600 for v in s["travel_minutes"]),
        budget=s["estimated_budget"], zero_budget=int(not s["estimated_budget"]),
        sourced=sum(bool(a.get("retrieval_channels")) for a in stops),
        from_graph=sum(any(v.startswith("graph_") for v in a.get("retrieval_channels", [])) for a in stops),
        drafted=sum(int(r["drafted"]) for r in records),
        with_evidence=sum(len(r["visits"]) for r in records if r["has_evidence"]),
        labels="、".join(s["stops"]))
    return out


def run(folder):
    rows = []
    inputs = {}
    identity = set()
    for path in sorted(folder.glob("*.json")):
        d = json.loads(path.read_text("utf8"))
        assert inputs.setdefault(d["case"], d["request"]) == d["request"]
        identity.add((d["db"], d["model"]))
        rows.append(score(d))
    if not rows:
        raise ValueError("No trials")
    assert len(identity) == 1
    groups = sorted(set(r["group"] for r in rows))
    complete = Counter((r["rep"], r["case"]) for r in rows if r["success"])
    for r in rows:
        r["paired"] = int(complete[r["rep"], r["case"]] == len(groups))
    paired = [r for r in rows if r["paired"]]
    report = []
    for group in groups:
        attempts = [r for r in rows if r["group"] == group]
        ok = [r for r in attempts if r["success"]]
        totals = Counter()
        for r in ok:
            totals.update({k:v for k,v in r.items() if type(v) is int and k != "rep"})
        report.append(dict(group=group, attempts=len(attempts),
                           median_s=round(median(r["seconds"] for r in ok), 2) if ok else None, **totals))
    for filename, items in (("details",rows),("summary",report)):
        with (folder/f"{filename}.csv").open("w",encoding="utf-8-sig",newline="") as fp:
            writer=csv.DictWriter(fp,fieldnames=list(dict.fromkeys(k for r in items for k in r)))
            writer.writeheader()
            writer.writerows(items)
    if paired:
        with (folder/"paired.csv").open("w", encoding="utf-8-sig", newline="") as fp:
            writer = csv.DictWriter(fp, fieldnames=list(paired[0]))
            writer.writeheader()
            writer.writerows(paired)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    for row in run(args.folder):
        print(row)

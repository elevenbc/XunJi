"""Export per-day metrics and check that the controlled pairs are comparable."""
from collections import Counter
import csv
import json
from app.models.schemas import DayPlan
from .boundary_replay import OUT, stats


def read(path):
    return json.loads(path.read_text("utf8"))


def visits(row):
    return sorted((s["name"], s["visit_duration"]) for d in row["plan"]["days"] for s in d["attractions"])


def pairs(prefix):
    for f in sorted(OUT.glob(f"{prefix}-*-base.json")):
        a, b = read(f), read(f.with_name(f.name.replace("-base", "-new")))
        assert visits(a) == visits(b)
        if prefix == "final":
            assert a["keys"] == b["keys"] and len(a["keys"]) == 2
            assert a["metrics"]["draft_ids"] == b["metrics"]["draft_ids"]
            assert a["db"] == b["db"] and a["request"] == b["request"]
            print(a["case"], "original prompt hashes match",
                  [key == read(OUT / f"response-{a['case']}-{i}.json")["key"] for i,key in enumerate(a["keys"])])
        for d, e in zip(a["plan"]["days"], b["plan"]["days"], strict=True):
            assert d["date"] == e["date"]
            yield f.stem[:-5] + str(d["day_index"]+1), d, e


def main():
    rows = []
    for prefix in ("fixed", "final"):
        totals = [Counter(), Counter()]
        for key, d, e in pairs(prefix):
            fields = {}
            for i, (label, day) in enumerate([("旧",d), ("新",e)]):
                t = day["timeline"]
                u = stats(DayPlan.model_validate(day))
                u.update(passed=int(t["status"] == "PASS"), wait=sum(day["wait_before"].values()))
                totals[i].update(u)
                titles = "全天分钟 起程或转场分钟 返程分钟 营业未知站数 硬冲突 明确等待分钟 已知站间段 站间段总数".split()
                values = [t["travel_minutes"], t["inbound_minutes"], t["outbound_minutes"], u["unknown_stops"],
                          u["hard"], u["wait"], u["known"], u["legs"]]
                fields.update({label + k: v for k, v in zip(titles, values, strict=True)})
            rows.append({"样本":key, "日期":e["date"], "起点":e["start_anchor"], "终点":e["end_anchor"],
                         "新起点处理":e["timeline"]["origin"]["reason"],
                         "新终点处理":e["timeline"]["destination"]["reason"], **fields})
        print(prefix, totals)
    with (OUT/"comparison.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


if __name__ == "__main__":
    main()

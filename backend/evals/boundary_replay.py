"""Re-evaluate persisted travel decisions and opening hours only. No network or model."""
from collections import Counter
import csv
import json
from pathlib import Path

from app.models.schemas import TripPlan
from app.services.endpoints import select_endpoint
from app.services.timeline import build_timeline, TIME_CONFLICTS

ROOT = Path("data/xhs_fill")
OLD = ROOT / "planner-trials"
OUT = ROOT / "boundary-review"


def paired():
    runs = [json.loads(p.read_text("utf8")) for p in sorted(OLD.glob("*.json"))]
    labels = {"M0", "M1", "M2", "M3"}
    complete = Counter((r["case"], r["rep"]) for r in runs if "plan" in r and r["arm"] in labels)
    return [r for r in runs if r["arm"] in labels and complete[r["case"], r["rep"]] == 4 and "plan" in r]


def stats(d):
    flags = Counter(w.code for w in d.warnings)
    return dict(full=int(d.timeline.travel_minutes is not None), missing=int(bool(flags["hours_unknown"])),
                unknown_stops=flags["hours_unknown"], hard=int(bool(flags.keys() & TIME_CONFLICTS)),
                legs=max(0, len(d.attractions)-1),
                known=sum(a.travel_minutes is not None for a in d.attractions[1:]))


def local_replay():
    rows = []
    # Earlier offline audit recorded the old endpoint function chosen on each frozen input.
    with (OLD / "endpoint-audit.csv").open(encoding="utf-8-sig") as f:
        gates = {(r[0], r[1]): r[11:15] for r in list(csv.reader(f))[1:]}
    for run in paired():
        plan = TripPlan.model_validate(run["plan"])
        for i, day in enumerate(plan.days):
            arm = run["arm"]
            key = f"{run['case']}{run['rep']}-{i+1}"
            prior = plan.days[i-1] if i else None
            old = gates[arm, key][0:2] if arm in {"M0", "M1"} else gates[arm, key][2:4]
            previous = prior.overnight_zone if prior else ""
            original = stats(day)
            stops = day.attractions
            durations = [day.timeline.inbound_minutes, day.timeline.outbound_minutes]
            reasons = {}
            for n, (name, city, hotel, zone) in enumerate([
                (day.start_anchor or previous, prior.city if prior else day.city, prior.hotel if prior else None, previous),
                (day.end_anchor or day.overnight_zone, day.city, day.hotel, day.overnight_zone)
            ]):
                ep, query = select_endpoint(name, city, hotel, zone,
                    required=day.is_transfer_day and (not stops or not n))
                side = "end" if n else "start"
                reasons[side] = name
                reasons[side+"_old"] = old[n]
                reasons[side+"_decision"] = ep.reason or "not_required"
                reasons[side+"_hotel"] = ep.poi_name
                # Named lookups retain the observed duration only if policy and target are unchanged.
                # No raw geocoder payload was saved. These are historical values, not fresh verifications.
                retain = (ep.reason == "selected_hotel" and old[n] == "复用酒店"
                          or query and old[n] == "请求定位" and not query.endswith("枢纽")
                          or ep.status == "not_required")
                if not retain:
                    durations[n if stops else 0] = None
            day.warnings = []
            build_timeline(day, [s.travel_minutes for s in stops[1:]], *durations)
            rows.append(dict(arm=arm, sample=key, **reasons, **{"old_"+k:v for k,v in original.items()},
                             **stats(day), flags=",".join(w.code for w in day.warnings if w.code in TIME_CONFLICTS)))
    OUT.mkdir(exist_ok=True)
    with (OUT / "replay.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    for g in sorted(set(r["arm"] for r in rows)):
        selected = [r for r in rows if r["arm"] == g]
        print(g, len(selected), {k:sum(r[k] for r in selected) for k in rows[0] if isinstance(rows[0][k], int)})
    print("New hotel bindings", [r["sample"] for r in rows if r["arm"] == "M3" for s in ("start","end")
                                  if r[s+"_hotel"] and r[s+"_old"] != "复用酒店"])


if __name__ == "__main__":
    local_replay()

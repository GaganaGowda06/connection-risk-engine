#!/usr/bin/env python3
# ruff: noqa: E501
"""What the site said about whole journeys and switching, against what the trains then did.

    PYTHONPATH=. uv run python scripts/passenger_check_journeys.py        # about a minute

Random journeys at random minutes of the replay day, 2026-10-08. That is a validation day, so this
is a check that the answers behave, not a test result. The advice only sees what was known at that
minute; the day's end is read afterwards to mark it. Writes reports/passenger/journeys.json.
"""

import random
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

from rail_risk.passenger import api as A
from rail_risk.passenger.clock import parse_utc
from rail_risk.passenger.upkeep import write_json

FIRST, LAST = parse_utc("2026-10-08T05:30"), parse_utc("2026-10-08T19:00")
END = parse_utc("2026-10-09T03:00")
MORE = ["AST", "HGT", "COV", "OXF", "BAN", "PRE", "SHF", "NOT", "EXD", "DBY", "SOU", "BTH"]
WORKERS, EACH = 6, 110


def call(t: dict, crs: str, ev: str) -> dict | None:
    return next((c for c in reversed(t["calls"]) if c["crs"] == crs and c[ev] is not None), None)


def really(x: dict, d: str, now: int) -> int | None:
    """When somebody who set out on `x` got to `d`, taking the next train after a missed change."""
    part = x["id"].split("-")
    trains = [A.board().train(r, END) for r in part[:2]] if x["hub"] else [A.board().train(part[0], END)]  # fmt: skip
    if None in trains or (end := call(trains[-1], d, "arr")) is None:
        return None
    if not x["hub"]:
        return end["arr_actual"]
    ca, cz = call(trains[0], x["hub"], "arr"), call(trains[1], x["hub"], "dep")
    if not ca or not cz or ca["arr_actual"] is None:
        return None
    ready = ca["arr_actual"] + 60 * A.minutes_needed(x["hub"], *x["tocs"])
    c = A.Change(trains[0], ca, trains[1], cz, x["hub"], x["start"], end)
    got = []
    for t in [trains[1], *(A.board().train(y.z["rid"], END) for y in A.later_changes(c, d, now))]:
        z, e = call(t, x["hub"], "dep"), call(t, d, "arr")
        if z and e and z["dep_actual"] and e["arr_actual"] and ready <= z["dep_actual"]:
            got.append(e["arr_actual"])
    return min(got, default=None)


def one(seed: int) -> tuple[list, list]:
    rng, trips, advice = random.Random(seed), [], []  # noqa: S311
    places = [h for h in [*A.scorer().hubs, *MORE] if A.board().station_name(h)]
    for _ in range(EACH):
        (o, d), now = rng.sample(places, 2), rng.randint(FIRST, LAST)
        found = [x for x in A.options_for(o, d, now) if not x["cancelled"]]
        real = {x["id"]: really(x, d, now) for x in found}
        for x in found:
            if x["hub"] and x["trip"] and x["trip"].at(0.5) and real[x["id"]]:
                t, plan = x["trip"], x["finish"]["arr"]
                trips.append((real[x["id"]], t.at(0.1), t.at(0.5), t.at(0.9) or 9e18, A.best(x["finish"], "arr"), 1 - t.by(plan + 899), plan))  # fmt: skip
        for me in found:
            others = [x for x in found if x["id"].split("-")[0] != me["id"].split("-")[0] and x["leaves"] >= me["start"]["dep"]]  # fmt: skip
            said = A.J.advise(me, others)
            if said["say"] == "switch" and real[me["id"]] and real[said["pick"]["id"]]:
                advice.append(("switch", real[me["id"]] - real[said["pick"]["id"]]))
            elif said["say"] == "stay" and real[me["id"]]:
                best = min((real[x["id"]] for x in others if real[x["id"]]), default=9e18)
                advice.append(("stay", real[me["id"]] - best))
    return trips, advice


def main() -> None:
    with ProcessPoolExecutor(WORKERS) as ex:
        got = list(ex.map(one, range(WORKERS)))
    real, lo, mid, hi, naive, p, plan = np.array([t for g in got for t in g[0]], dtype=float).T
    saved = {k: np.array([s for g in got for (say, s) in g[1] if say == k]) / 60 for k in ("switch", "stay")}  # fmt: skip
    late = real >= plan + 900
    hard = saved["switch"]
    out = {
        "day": "2026-10-08", "journeys_with_a_change": len(real),
        "error_min": round(float(np.abs(mid - real).mean() / 60), 2),
        "error_ignoring_missed_changes_min": round(float(np.abs(naive - real).mean() / 60), 2),
        "there_by_the_9_in_10_time": round(float((real <= hi + 30).mean()), 4),
        "inside_range": round(float(((real >= lo - 30) & (real <= hi + 30)).mean()), 4),
        "late_15": {"said": round(float(p.mean()), 4), "happened": round(float(late.mean()), 4)},
        "switch": {"n": len(hard), "sooner": round(float((hard > 0).mean()), 4), "later": round(float((hard < 0).mean()), 4), "median_min_saved": round(float(np.median(hard)), 1)},
        "stay": {"n": len(saved["stay"]), "another_was_5_min_sooner": round(float((saved["stay"] >= 5).mean()), 4)},
    }  # fmt: skip
    write_json(Path("reports/passenger/journeys.json"), out)
    print(out)


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
# ruff: noqa: E501, S311
"""The early warning, the be-there-by planner and the followed journey against what trains did.

    PYTHONPATH=. uv run python scripts/passenger_check_trips.py        # about 2 minutes

Everything is asked with what was known at that minute, on 7 and 8 October 2026. Both are
validation days, so this is a check that the answers behave, not a test result. The end of the day
is read afterwards to mark them. Writes reports/passenger/trips.json.
"""

import argparse
import json
import os
import random
from concurrent.futures import ProcessPoolExecutor
from datetime import date, timedelta
from pathlib import Path

import numpy as np
from scripts.passenger_check_journeys import MORE, really

from rail_risk.passenger import api as A
from rail_risk.passenger import planner as P
from rail_risk.passenger.clock import parse_utc
from rail_risk.passenger.upkeep import write_json

# other open days need a board of their own (build_board.py --out, RAIL_BOARD)
DAYS = tuple(os.environ.get("CHECK_DAYS", "2026-10-07,2026-10-08").split(","))
END = f"{date.fromisoformat(DAYS[-1]) + timedelta(days=1)}T03:00"
WORKERS = 8
STEP_S = 180


def places() -> list[str]:
    return [h for h in [*A.scorer().hubs, *MORE] if A.board().station_name(h)]


def ran(x: dict, d: str, now: int) -> int | None | bool:
    """When this journey ended: False when its first train was cancelled, None when not reported."""
    import scripts.passenger_check_journeys as C

    C.END = parse_utc(END)
    t = A.board().train(x["id"].split("-")[0], C.END)
    if t is None:
        return False
    stops = [c for c in t["calls"] if c["seq"] == x["start"]["seq"] or c["crs"] == (x["hub"] or d)]
    if any(c["cancelled"] for c in stops):
        return False
    return really(x, d, now)


# ---------------------------------------------------------------- each part, one seed at a time


def warned(at: int) -> list[tuple]:
    """(error with the warning, error without, inside with, inside without) at the last stop."""
    out = []
    lo, hi = at, at + 90 * 60
    rows = A.board().con.execute(
        "SELECT DISTINCT z FROM turns JOIN visits v ON v.rid = z WHERE v.arr IS NULL AND v.dep BETWEEN ? AND ?", (lo, hi))  # fmt: skip
    end = parse_utc(END)
    for (rid,) in rows.fetchall():
        t = A.known_train(rid, at)
        w = t and A.turn(t, at)
        if not w or not w["cell"]:
            continue
        z = t["calls"][-1]
        real = A.board().train(rid, end)
        act = next((c["arr_actual"] for c in reversed(real["calls"]) if c["tpl"] == z["tpl"]), None) if real else None  # fmt: skip
        if act is None or z["arr"] is None:
            continue
        new = A.ends_at(t, z, at)
        old = A.spread().quantiles(A.best(z, "arr"), z["arr"], w["first"]["dep"], True, at)
        out.append((abs(new[3] - act), abs(old[3] - act), new[1] - 30 <= act <= new[5] + 30, old[1] - 30 <= act <= old[5] + 30))  # fmt: skip
    return out


def planned(seed: int) -> list[tuple]:
    """(chance said, there in time, asked for, was the pick) for journeys to a deadline."""
    rng, out = random.Random(seed), []
    for _ in range(14):
        o, d = rng.sample(places(), 2)
        day = rng.choice(DAYS)
        now = rng.randint(parse_utc(f"{day}T04:30"), parse_utc(f"{day}T14:00"))
        deadline = (now + rng.randint(90, 600) * 60) // 900 * 900
        sure = rng.choice((0.8, 0.9, 0.95))
        got = P.arrive_by(A, o, d, deadline, now, sure)
        listed = [x for x in (*got["earlier"], got["pick"], *got["later"]) if x]
        for x in listed:
            end, rest = ran(x, d, now), got["found"][got["found"].index(x) + 1 :]
            while end is False and rest:  # cancelled: they take the best one that leaves after it
                y = max(rest, key=lambda y: y["by"])
                end, rest = ran(y, d, now), rest[rest.index(y) + 1 :]
            if end is None:
                continue
            out.append((x["by"], end is not False and end <= deadline + 59, sure, x is got["pick"]))
    return out


def follow(mine: str, o: str, d: str, now: int, obey: bool) -> tuple[int | None, int, int, tuple]:
    """Walk through a journey a few minutes at a time. (arrival, optional changes of plan, all
    changes, the point where the first optional one came)"""
    asked = forced = 0
    first = None
    stop = now + 7 * 3600
    while now < stop:
        w = P.watch(A, mine, o, d, now)
        if w["stage"] == "arrived":
            return w["me"]["finish"]["arr_actual"], asked, forced, first
        mine, o, a = w["mine"], w["from"], w["alert"]
        if a and a["pick"]:
            must = a["code"] in ("missed", "cancelled")
            if not must and first is None:
                first = (mine, o, now)
            if must or obey:
                asked, forced = asked + (not must), forced + must
                mine, o = a["pick"]["id"], a["from"] or o
        now += STEP_S
    return None, asked, forced, first


def guarded(seed: int) -> list[tuple]:
    """(arrival when following the advice, arrival without, optional changes, forced changes)"""
    rng, out = random.Random(1000 + seed), []
    for _ in range(5):
        o, d = rng.sample(places(), 2)
        day = rng.choice(DAYS)
        now = rng.randint(parse_utc(f"{day}T05:30"), parse_utc(f"{day}T18:00"))
        found = [x for x in A.options_for(o, d, now, A.iso(now + 1800)[:16], 60) if not x["cancelled"] and x["likely"]]  # fmt: skip
        if not found:
            continue
        mine = min(found, key=lambda x: x["likely"])["id"]
        end, asked, forced, first = follow(mine, o, d, now, True)
        base = follow(*first[:2], d, first[2], False)[0] if first else end
        out.append((end, base, asked, forced))
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--seeds", type=int, default=24)
    ap.add_argument("--out", type=Path, default=Path("reports/passenger/trips.json"))
    args = ap.parse_args()
    n = args.seeds
    every = [parse_utc(f"{d}T05:00") + 1200 * k for d in DAYS for k in range(0, 48)]
    with ProcessPoolExecutor(WORKERS) as ex:
        a = ex.map(warned, every, chunksize=4)
        b, c = ex.map(planned, range(n)), ex.map(guarded, range(n))
        a, b, c = ([r for part in x for r in part] for x in (a, b, c))
    e = np.array(a, dtype=float)
    p = np.array(b, dtype=float)
    pick = p[p[:, 3] == 1]
    done = [r for r in c if r[0] and r[1]]
    saved = np.array([(r[1] - r[0]) / 60 for r in done if r[2]])
    out = {
        "days": DAYS,
        "early_warning_arrivals": {"n": len(e), "error_min": round(e[:, 0].mean() / 60, 2), "error_without_min": round(e[:, 1].mean() / 60, 2),
                                   "inside_80": round(e[:, 2].mean(), 3), "inside_80_without": round(e[:, 3].mean(), 3)},
        "be_there_by": {
            "picks": {str(s): {"n": int((pick[:, 2] == s).sum()), "said": round(pick[pick[:, 2] == s, 0].mean(), 3), "in_time": round(pick[pick[:, 2] == s, 1].mean(), 3)} for s in (0.8, 0.9, 0.95)},
            "all_shown": [{"from": lo, "n": int(m.sum()), "said": round(p[m, 0].mean(), 3), "in_time": round(p[m, 1].mean(), 3)}
                          for lo, hi in ((0, 0.4), (0.4, 0.7), (0.7, 0.9), (0.9, 0.95), (0.95, 1.01)) if (m := (p[:, 0] >= lo) & (p[:, 0] < hi)).any()],
        },
        "following": {"journeys": len(done), "no_end_reported": len(c) - len(done), "told_to_change_plan": len(saved),
                      "alerts_most_on_one_journey": max((r[2] + r[3] for r in c), default=0), "journeys_forced_to_change": sum(r[3] > 0 for r in c),
                      "sooner": round(float((saved > 0).mean()), 3) if len(saved) else None, "later": round(float((saved < 0).mean()), 3) if len(saved) else None,
                      "mean_min_saved_when_told": round(float(saved.mean()), 1) if len(saved) else None,
                      "median_min_saved_when_told": round(float(np.median(saved)), 1) if len(saved) else None},
    }  # fmt: skip
    write_json(args.out, json.loads(json.dumps(out, default=float)))
    print(json.dumps(out, default=float, indent=1))


if __name__ == "__main__":
    main()

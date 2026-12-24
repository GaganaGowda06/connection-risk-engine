#!/usr/bin/env python3
"""The final test, once, on the locked days that are on disk.

    uv run python scripts/passenger_final.py rehearse [--raw DAY DAY DAY]   # open days only
    uv run python scripts/passenger_final.py freeze                         # after the last commit
    uv run python scripts/passenger_final.py run                            # once

rehearse runs the same code on validation days, giving them a mix of full and daytime days with
days missing in between. With --raw it also parses those days again from the raw files, split over
two folders, and scores them from that. freeze writes reports/final_test/freeze.json. run checks the
freeze, parses, scores, then writes results.json and scored.json, which closes the locked days. If
it stops half way, run it again: it carries on, and shows no result until every day is scored.
"""

import argparse
import json
import os
import shutil
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from datetime import date
from pathlib import Path

from rail_risk.baselines.split import network_split
from rail_risk.ingest import pport_extract as P
from rail_risk.passenger import final as T
from rail_risk.passenger import upkeep as U

PPORT = Path("data/interim/pport")
WORK = Path("data/interim/final")
REHEARSAL = Path("data/interim/final_rehearsal")
MIN_FREE_GB = 15


def score(root: Path, kinds: dict, out: Path, run_id: str, split: str, workers: int) -> None:
    jobs = [(root, d, k, out, run_id, split) for d, k in kinds.items()]
    with ProcessPoolExecutor(workers) as ex:
        for line in ex.map(T.score_day, jobs):
            print("scored", line, flush=True)


def two_folders(days: list[date], dest: Path) -> list[Path]:
    """The raw files of open days, every second hour in another folder, as on the locked days."""
    roots = [dest / "a", dest / "b"]
    for d in days:
        for h in range(24):
            src = (T.ROOTS[0] / str(d) / f"{h:02d}.pport.gz").resolve()
            if src.exists():
                link = roots[h % 2] / str(d) / src.name
                link.parent.mkdir(parents=True, exist_ok=True)
                link.symlink_to(src)
    return roots


def rehearse(args: argparse.Namespace) -> None:
    run_id = U.served()
    valid = list(network_split()[0].validation)
    work = REHEARSAL / ("from_raw" if args.raw else "pattern")
    shutil.rmtree(work, ignore_errors=True)
    out = work / "scored"
    if args.raw:
        days = sorted(args.raw)
        if not set(days) <= set(valid):
            raise SystemExit("only validation days can be rehearsed")
        root = work / "pport"
        good = T.parse(days, two_folders(days, work / "raw"), root, args.workers)
        kinds = T.kinds(days, good)
        P.build_stop_actuals(root, [d for d, k in kinds.items() if k == "full"])
    else:
        # the locked pattern: a run of full days, then daytime days with every third one missing
        root, late = PPORT, valid[8:]
        kinds = dict.fromkeys(valid[4:8], "full")
        kinds |= {d: "daytime" for i, d in enumerate(late) if i % 3 != 1}
    print({str(d): k for d, k in kinds.items()}, flush=True)
    score(root, kinds, out, run_id, "train_pool", args.workers)
    res = T.report(out, list(kinds), run_id, T.validation_history(min(kinds), run_id))
    U.write_json(work / "results.json", res)
    print(json.dumps(brief(res), indent=1))


def brief(res: dict) -> dict:
    out = {"goals": res["goals"]}
    for name, g in res["groups"].items():
        c, a = g["changes"], g["arrivals"]
        out[name] = {
            "days": len(g["days"]),
            "changes": {
                k: c["unseen"][k] for k in ("n", "brier", "simple_brier", "ece", "range80")
            },
            "hubs_that_pass": c["goal_5"]["hubs_that_pass"],
            "arrival_coverage": a["coverage"],
            "arrival_mae": {h: v["mae"] for h, v in a["by_horizon"].items()},
        }
    return out


def freeze() -> None:
    if P.FRESH_DONE.exists():
        raise T.NotReady("the final test was already run")
    U.write_json(P.FRESH_FREEZE, T.make_freeze(U.served()))
    print(f"wrote {P.FRESH_FREEZE}; commit it, then run")


def run(args: argparse.Namespace) -> None:
    f = T.check_freeze(P.FRESH_FREEZE)
    P.fresh_gate()
    if shutil.disk_usage(".").free / 1e9 < MIN_FREE_GB:
        raise T.NotReady(f"less than {MIN_FREE_GB} GB of disk is free")
    mark = WORK / "freeze.json"
    if mark.exists() and mark.read_text() != P.FRESH_FREEZE.read_text():
        raise T.NotReady(f"{WORK} holds work from another freeze; look at it, then move it away")
    WORK.mkdir(parents=True, exist_ok=True)
    mark.write_text(P.FRESH_FREEZE.read_text())
    days, root, out = [date.fromisoformat(d) for d in f["days"]], WORK / "pport", WORK / "scored"
    good = T.parse(days, T.ROOTS, root, args.workers)
    kinds = T.kinds(days, good)
    P.build_stop_actuals(root, [d for d, k in kinds.items() if k == "full"])
    score(root, kinds, out, f["pmiss_run"], "fresh_test", args.workers)
    history = T.validation_history(min(kinds), f["pmiss_run"])
    res = T.report(out, list(kinds), f["pmiss_run"], history)
    left = sorted(set(f["days"]) - {str(d) for d in kinds})
    res |= {"commit": f["commit"], "pmiss_run": f["pmiss_run"], "arrival_run": f["arrival_run"],
            "days_dropped_at_parsing": left}  # fmt: skip
    U.write_json(T.REPORT / "results.json", res)
    U.write_json(P.FRESH_DONE, {"commit": f["commit"], "days": len(kinds), "goals": res["goals"]})
    print(json.dumps(brief(res), indent=1))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("what", choices=["rehearse", "freeze", "run"])
    ap.add_argument("--raw", nargs="+", type=date.fromisoformat)
    ap.add_argument("--workers", type=int, default=5)
    args = ap.parse_args()
    t0 = time.time()
    try:
        {"rehearse": lambda: rehearse(args), "freeze": freeze, "run": lambda: run(args)}[
            args.what
        ]()
    except (T.NotReady, PermissionError) as e:
        print(f"Not run: {e}", file=sys.stderr)
        return 2
    print(f"{time.time() - t0:.0f} s")
    return 0


if __name__ == "__main__":
    os.environ.setdefault("OMP_NUM_THREADS", "2")
    raise SystemExit(main())

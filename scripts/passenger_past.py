#!/usr/bin/env python3
# ruff: noqa: E501
"""What the passenger site knows from past days (rail_risk.passenger.past).

uv run python scripts/passenger_past.py            # spread.json from train days, then the runs table

The arrival ranges are fitted on every fifth train day and checked on the validation days, which
are written beside them. The runs table covers every open day from --first, with the days the final
test has used (records.open_days).
"""

import argparse
import json
from concurrent.futures import ProcessPoolExecutor
from datetime import date
from pathlib import Path

import numpy as np

from rail_risk.baselines.split import network_split
from rail_risk.ingest import pport_extract as P
from rail_risk.passenger import daytime as D
from rail_risk.passenger import past as H
from rail_risk.passenger import records as K
from rail_risk.passenger.upkeep import write_json

ROOT = Path("data/interim/pport")
REF = Path("data/interim/ref/tiploc_crs.parquet")
RUNS = Path("data/interim/passenger/past.sqlite")


def one(day: date) -> dict:
    return H.errors(ROOT, day, REF).fetchnumpy()


def runs_of(job: tuple[date, str]) -> list[tuple]:
    day, kind = job
    if kind == "open":
        return H.day_runs(ROOT, day, K.hub_places())
    with P.reading_split("fresh_test", "train_records"):
        if P.closed_days([day], "fresh_test"):
            raise PermissionError(f"{day} is kept for the next final test")
        only = D.daytime_trains(K.USED, day) if kind == "daytime" else None
        return H.day_runs(K.USED, day, K.hub_places(), only)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--first", type=date.fromisoformat, default=date(2026, 7, 27))
    ap.add_argument("--only-runs", action="store_true", help="leave the arrival ranges as they are")
    args = ap.parse_args()
    if not args.only_runs:
        ranges()
    with ProcessPoolExecutor(4) as ex:
        rows = [r for day in ex.map(runs_of, K.open_days(args.first)) for r in day]
    n = H.write_runs(rows, RUNS)
    print(len({r[5] for r in rows}), "days", n, "rows", f"{RUNS.stat().st_size / 1e6:.0f} MB")


def ranges() -> None:
    split, _ = network_split()
    fit, check = list(split.train)[::5], list(split.validation)
    with ProcessPoolExecutor(4) as ex:
        got = list(ex.map(one, [*fit, *check]))
    cells = H.fit_spread(got[: len(fit)])
    write_json(H.SPREAD, {"levels": H.LEVELS, "days": [str(d) for d in fit], "cells": cells})
    s = H.Spread()
    val = {k: np.concatenate([p[k] for p in got[len(fit) :]]) for k in (*H.KEYS, "err")}
    err, lead = val["err"], val["lead"]
    q = s.q[H.cell(*(val[k] for k in H.KEYS))]
    inside = (err >= q[:, 1]) & (err <= q[:, 5])
    b = H._bin(H.LEADS, lead)
    checked = {
        "days": [str(check[0]), str(check[-1])], "n": len(err), "inside_80": round(float(inside.mean()), 4),
        "inside_80_by_lead": {str(H.LEADS[k]): round(float(inside[b == k].mean()), 4) for k in range(len(H.LEADS))},
        "inside_80_last_stop": round(float(inside[val["last"] == 1].mean()), 4),
        "inside_80_last_stop_after_2h": round(float(inside[(val["last"] == 1) & (val["run"] >= 120)].mean()), 4),
        "error_min": round(float(np.abs(err - q[:, 3]).mean()), 3),
        "feed_error_min": round(float(np.abs(err).mean()), 3),
    }  # fmt: skip
    write_json(H.SPREAD, {"levels": H.LEVELS, "days": [str(d) for d in fit], "checked": checked, "cells": cells})  # fmt: skip
    print(json.dumps(checked))


if __name__ == "__main__":
    main()

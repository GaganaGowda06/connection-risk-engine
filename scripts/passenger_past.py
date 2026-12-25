#!/usr/bin/env python3
# ruff: noqa: E501
"""What the passenger site knows from past days (rail_risk.passenger.past).

uv run python scripts/passenger_past.py            # spread.json from train days, then the runs table

The arrival ranges are fitted on every fifth train day and checked on the validation days, which
are written beside them. The runs table covers the open days from --first to --last.
"""

import argparse
import json
from concurrent.futures import ProcessPoolExecutor
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

from rail_risk.baselines.split import network_split
from rail_risk.connections import build as B
from rail_risk.passenger import past as H
from rail_risk.passenger.upkeep import write_json

ROOT = Path("data/interim/pport")
REF = Path("data/interim/ref/tiploc_crs.parquet")
RUNS = Path("data/interim/passenger/past.sqlite")


def one(day: date) -> dict:
    return H.errors(ROOT, day, REF).fetchnumpy()


def runs_of(day: date) -> list[tuple]:
    return H.day_runs(ROOT, day, hub_places())


def hub_places() -> list[str]:
    hubs = B.load_config(Path("config/passenger.yaml"))["hubs"]
    tc = pd.read_parquet(REF)
    return sorted(tc[tc["crs"].isin(hubs)]["tiploc"].unique())


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--first", type=date.fromisoformat, default=date(2026, 7, 27))
    ap.add_argument("--last", type=date.fromisoformat, default=date(2026, 10, 7))
    args = ap.parse_args()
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
    open_days = sorted(d for b in (split.train, split.validation) for d in b if args.first <= d <= args.last)  # fmt: skip
    with ProcessPoolExecutor(4) as ex:
        rows = [r for day in ex.map(runs_of, open_days) for r in day]
    n = H.write_runs(rows, RUNS)
    print(len(open_days), "days", n, "rows", f"{RUNS.stat().st_size / 1e6:.0f} MB")


if __name__ == "__main__":
    main()

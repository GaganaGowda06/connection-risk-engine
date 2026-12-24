#!/usr/bin/env python3
# ruff: noqa: E501
"""Rehearse the daytime rule on validation days: does a day scored from its own files alone give
the same answers as the same trains scored with every file?

    uv run python scripts/passenger_rehearse_daytime.py [--workers 5]

Writes reports/passenger/daytime_rehearsal.json. Exit 1 when a limit below is broken. The limits
were set before the first run.
"""

import argparse
import json
import os
from concurrent.futures import ProcessPoolExecutor
from datetime import date
from pathlib import Path

import joblib
import numpy as np
import pandas as pd

from rail_risk.baselines.split import network_split
from rail_risk.connections import baseline as BL
from rail_risk.connections import build as B
from rail_risk.connections import data as DD
from rail_risk.evaluation import _bin_stats
from rail_risk.passenger import daytime as D
from rail_risk.passenger import upkeep as U
from rail_risk.passenger.score import Scorer

ROOT = Path("data/interim/pport")
OUT = Path("reports/passenger/daytime_rehearsal.json")
KEY = ["in_rid", "out_rid", "hub", "plan_arr_in", "plan_dep_out", "horizon_min"]
LIMITS = {
    "labels_changed": 0.001,  # share of shared rows whose outcome differs
    "brier_shift": 0.0005,  # either end of the 95% interval, same rows, own files minus all files
    "range_shift": 0.01,  # share of arrivals inside the 80% range, own files minus all files
    "lost_within_2h": 0.03,  # share of rows up to 120 minutes ahead that own files cannot make
}


COLS = [
    *KEY, "ssd", "daytime", "miss", "p_model", "p_bar", "in_late_final_min", "arr_lo", "arr_hi",
]  # fmt: skip


def one(day: date) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """The day scored with every file and with its own, and how far its arrivals fell outside."""
    B.MEMORY_LIMIT, B.THREADS = "3GB", 2
    cfg = B.load_config(Path("config/passenger.yaml"))
    tc = pd.read_parquet("data/interim/ref/tiploc_crs.parquet")
    mct, thin = B.load_mct_table(), int(cfg["thin"]["validation"])
    full, _ = B.build_day(ROOT, day, cfg, mct, tc, thin)
    own = D.build_day(ROOT, day, cfg, mct, tc, thin)
    full["daytime"] = False
    trains = D.daytime_trains(ROOT, day)
    full.loc[full["in_rid"].isin(trains) & full["out_rid"].isin(trains), "daytime"] = True
    own["daytime"] = True
    scorer = Scorer(U.MODELS / f"{U.served()}.joblib", U.GUARD)

    def scored(df: pd.DataFrame) -> pd.DataFrame:
        df = DD.labelled(df[df["out_dep_late_s"].isna()])
        df = scorer.predict(df[DD.not_arrived(df)].reset_index(drop=True))
        return df.assign(p_bar=BL.predict(scorer.bar, df))[COLS]

    misses = U.range_misses(scorer.model, DD.labelled(own[own["out_dep_late_s"].isna()]))
    return scored(full), scored(own), misses


def follow(misses: list[pd.DataFrame], fallback: dict, held: list[str], every: int) -> dict:
    """Share of arrivals inside the range when each day's widths come from the daytime days before
    it, with only one day in `every` available, as in the locked months."""
    kept = []
    for i in range(len(misses)):
        before = misses[:i][::-every][: U.WIDTH_DAYS]
        if len(before) < 3:
            continue
        w, x = U.widths_for(before, fallback), misses[i]
        lim = [
            w.get(h, {}).get(str(k), fallback[k]) for h, k in zip(x["hub"], x["lead"], strict=True)
        ]
        kept.append(x.assign(inside=x["s"] <= np.array(lim), one=x["s"] <= x["lead"].map(fallback)))
    if not kept:
        return {"days": 0}
    k = pd.concat(kept)
    new = k[k["hub"].isin(held)]
    return {
        "days": len(kept), "all": round(float(k["inside"].mean()), 4),
        "new_stations": round(float(new["inside"].mean()), 4),
        "worst_station": round(float(k.groupby("hub")["inside"].mean().min()), 4),
        "new_stations_one_width_for_all": round(float(new["one"].mean()), 4),
    }  # fmt: skip


def summary(df: pd.DataFrame) -> dict:
    y, p = df["miss"].to_numpy(float), df["p_model"].to_numpy()
    brier, ece, _ = _bin_stats(p, y, 10)
    late = df["in_late_final_min"]
    inside = late.between(df["arr_lo"], df["arr_hi"])[late.notna()]
    gain = (p - y) ** 2 - (df["p_bar"].to_numpy() - y) ** 2
    return {
        "n": len(df), "miss_rate": round(float(y.mean()), 4), "brier": round(brier, 5),
        "ece": round(ece, 4), "minus_simple_ci95": U.day_ci(gain, df["ssd"].astype(str).to_numpy()),
        "range80": round(float(inside.mean()), 4),
    }  # fmt: skip


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--workers", type=int, default=5)
    ap.add_argument("--first", type=int, help="only the first N days, and write no report")
    args = ap.parse_args()
    run = U.served()
    blob = joblib.load(U.MODELS / f"{run}.joblib")
    days = list(network_split()[0].validation)[: args.first]
    with ProcessPoolExecutor(args.workers) as ex:
        parts = list(ex.map(one, days))

    full, own = (pd.concat([p[i] for p in parts], ignore_index=True) for i in (0, 1))
    if full.duplicated(KEY).any() or own.duplicated(KEY).any():
        raise SystemExit("the key does not name one row, so the comparison would be wrong")
    day = full[full["daytime"]]
    cols = [*KEY, "ssd", "miss", "p_model", "in_late_final_min", "arr_lo", "arr_hi"]
    both = day[cols].merge(own[cols], on=[*KEY, "ssd"], suffixes=("", "_own"))
    e_own = (both["p_model_own"] - both["miss_own"]) ** 2
    diff = (e_own - (both["p_model"] - both["miss"]) ** 2).to_numpy()
    moved = (both["p_model_own"] - both["p_model"]).abs()
    late = both["in_late_final_min"].notna() & both["in_late_final_min_own"].notna()

    def hit(s: str) -> float:
        inside = both[f"in_late_final_min{s}"].between(both[f"arr_lo{s}"], both[f"arr_hi{s}"])
        return inside[late].mean()

    have = both.groupby("horizon_min").size()
    want = day.groupby("horizon_min").size()
    near = want.index <= 120
    lost = 1 - have.reindex(want.index).fillna(0) / want
    got = {
        "labels_changed": float((both["miss"] != both["miss_own"]).mean()),
        "brier_shift": U.day_ci(diff, both["ssd"].astype(str).to_numpy()),
        "range_shift": float(hit("_own") - hit("")),
        "lost_within_2h": float(1 - have.reindex(want.index[near]).sum() / want[near].sum()),
    }
    broken = [k for k, lim in LIMITS.items() if float(np.max(np.abs(got[k]))) > lim]
    out = {
        "run_id": run, "days": [str(d) for d in days], "window_uk": [D.START_HOUR, D.END_HOUR],
        "limits": LIMITS, "measured": got, "broken": broken,
        "same_rows": len(both), "rows_only_in_own_files": len(own) - len(both),
        "answers_moved_over_1_point": round(float((moved > 0.01).mean()), 5),
        "answers_moved_over_10_points": round(float((moved > 0.10).mean()), 5),
        "lost_by_lead": {str(int(k)): round(float(v), 4) for k, v in lost.items()},
        "all_trains_all_files": summary(full),
        "daytime_all_files": summary(day),
        "daytime_own_files": summary(own),
        "ranges_from_daytime_days": {
            name: follow([p[2] for p in parts], blob["width"], blob["config"]["held_hubs"], n)
            for name, n in (("every_day_there", 1), ("every_second_day_there", 2))
        },
        "daytime_share_of_rows": round(len(day) / len(full), 4),
        "by_day": {
            str(d): {"brier_own": round(float(np.mean(g.eo)), 5), "brier_all": round(float(np.mean(g.ea)), 5), "n": len(g)}
            for d, g in both.assign(eo=e_own, ea=e_own - diff).groupby("ssd")
        },
    }  # fmt: skip
    if args.first is None:
        U.write_json(OUT, out)
    print(json.dumps(out, indent=1, default=float))
    return int(bool(broken))


if __name__ == "__main__":
    os.environ.setdefault("OMP_NUM_THREADS", "4")
    raise SystemExit(main())

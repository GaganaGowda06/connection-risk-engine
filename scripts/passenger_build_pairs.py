#!/usr/bin/env python3
"""Pair tables for the passenger change model, one file per day.

uv run python scripts/passenger_build_pairs.py [--days D ...] [--workers 3] [--used]

Train and validation days by default. --used builds the days the final test has used instead:
used_train up to 2026-12-07, and used_check after it, which only compares models.
"""

import argparse
import json
import time
from concurrent.futures import ProcessPoolExecutor
from datetime import date
from pathlib import Path

import pandas as pd

from rail_risk.baselines.split import network_split
from rail_risk.connections import build as B
from rail_risk.ingest import pport_extract as P
from rail_risk.passenger import daytime as D

CONFIG = Path("config/passenger.yaml")
OUT = Path("data/interim/passenger/pairs")
USED = Path("data/interim/final/pport")
RESULTS = Path("reports/final_test/results.json")
CHECK_FROM = date(2026, 12, 8)
THIN = {"train": "train", "used_train": "train", "validation": "validation"}


def used_days() -> list[tuple[date, str, str]]:
    """(day, block, kind) of every day the final test scored."""
    groups = json.loads(RESULTS.read_text())["groups"]
    out = []
    for kind in ("full", "daytime"):
        for s in groups[kind]["days"]:
            d = date.fromisoformat(s)
            out.append((d, "used_check" if d >= CHECK_FROM else "used_train", kind))
    return sorted(out)


def build_used(d: date, kind: str, cfg: dict, tc: pd.DataFrame, thin: int) -> pd.DataFrame:
    with P.reading_split("fresh_test", "retrain"):
        if P.closed_days([d], "fresh_test"):
            raise PermissionError(f"{d} is kept for the next final test")
        if kind == "daytime":
            return D.build_day(USED, d, cfg, B.load_mct_table(), tc, thin)
        return B.build_day(USED, d, cfg, B.load_mct_table(), tc, thin)[0]


def one(job: tuple[date, str, str]) -> dict:
    d, block, kind = job
    dest = OUT / block / f"service_date={d}" / "part.parquet"
    if dest.exists():
        return {"ssd": str(d), "skipped": True}
    t0 = time.time()
    B.MEMORY_LIMIT, B.THREADS = "4GB", 3
    cfg = B.load_config(CONFIG)
    tc = pd.read_parquet("data/interim/ref/tiploc_crs.parquet")
    thin = int(cfg["thin"][THIN.get(block, "validation")])
    if block.startswith("used"):
        df = build_used(d, kind, cfg, tc, thin)
    else:
        df, _ = B.build_day(Path("data/interim/pport"), d, cfg, B.load_mct_table(), tc, thin)
    if len(df):
        # the site only asks about a second train that has not left yet
        df = df[df["out_dep_late_s"].isna()]
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".tmp")
    df.to_parquet(tmp, index=False)
    tmp.rename(dest)
    return {
        "ssd": str(d),
        "block": block,
        "rows": len(df),
        "seconds": round(time.time() - t0, 1),
        "peak_mb": B._rss_mb(),
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--days", nargs="*", type=date.fromisoformat)
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--used", action="store_true", help="the days the final test has used")
    args = ap.parse_args()
    split, _ = network_split()
    jobs = [(d, "validation", "full") for d in split.validation]
    jobs += [(d, "train", "full") for d in split.train]
    if args.used:
        jobs = used_days()
    if args.days:
        jobs = [j for j in jobs if j[0] in args.days]
    with ProcessPoolExecutor(args.workers) as ex:
        for st in ex.map(one, jobs):
            print(json.dumps(st), flush=True)


if __name__ == "__main__":
    main()

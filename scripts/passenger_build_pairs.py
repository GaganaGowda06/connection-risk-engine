#!/usr/bin/env python3
"""Pair tables for the passenger change model: train and validation days only, one file per day.

uv run python scripts/passenger_build_pairs.py [--days D ...] [--workers 3]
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

CONFIG = Path("config/passenger.yaml")
OUT = Path("data/interim/passenger/pairs")


def one(job: tuple[date, str]) -> dict:
    d, block = job
    dest = OUT / block / f"service_date={d}" / "part.parquet"
    if dest.exists():
        return {"ssd": str(d), "skipped": True}
    t0 = time.time()
    B.MEMORY_LIMIT, B.THREADS = "4GB", 3
    cfg = B.load_config(CONFIG)
    tc = pd.read_parquet("data/interim/ref/tiploc_crs.parquet")
    df, _ = B.build_day(
        Path("data/interim/pport"), d, cfg, B.load_mct_table(), tc, int(cfg["thin"][block])
    )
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
    args = ap.parse_args()
    split, _ = network_split()
    jobs = [(d, "validation") for d in split.validation]
    jobs += [(d, "train") for d in split.train]
    if args.days:
        jobs = [j for j in jobs if j[0] in args.days]
    with ProcessPoolExecutor(args.workers) as ex:
        for st in ex.map(one, jobs):
            print(json.dumps(st), flush=True)


if __name__ == "__main__":
    main()

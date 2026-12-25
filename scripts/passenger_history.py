#!/usr/bin/env python3
"""Every train's record at every stop, from the open days (rail_risk.passenger.history).

uv run python scripts/passenger_history.py --first 2026-07-25 --last 2026-10-07
"""

import argparse
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor
from datetime import date
from pathlib import Path

from rail_risk.baselines.split import network_split
from rail_risk.passenger import history as R

ROOT = Path("data/interim/pport")
REF = Path("data/interim/ref/tiploc_crs.parquet")


def one(job: tuple[date, Path]) -> int:
    day, folder = job
    return R.day_stops(ROOT, day, REF, folder / f"{day}.parquet")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--first", type=date.fromisoformat, default=date(2026, 7, 25))
    ap.add_argument("--last", type=date.fromisoformat, default=date(2026, 10, 7))
    ap.add_argument("--out", type=Path, default=R.HISTORY)
    args = ap.parse_args()
    t = time.monotonic()
    split, _ = network_split()
    days = sorted(d for d in (*split.train, *split.validation) if args.first <= d <= args.last)
    with tempfile.TemporaryDirectory(dir=args.out.parent) as tmp:
        with ProcessPoolExecutor(4) as ex:
            n = sum(ex.map(one, [(d, Path(tmp)) for d in days]))
        got = R.pack([Path(tmp) / f"{d}.parquet" for d in days], days, args.out)
    size, took = args.out.stat().st_size / 1e6, time.monotonic() - t
    print(n, "arrivals", got, f"{size:.0f} MB", f"{took:.0f} s")


if __name__ == "__main__":
    main()

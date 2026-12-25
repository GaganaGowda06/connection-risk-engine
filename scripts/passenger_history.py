#!/usr/bin/env python3
"""Every train's record at every stop, from the open days (rail_risk.passenger.history).

uv run python scripts/passenger_history.py

One file a day in data/interim/passenger/records, then the site's file from all of them. The days
the final test has used are open too. On those with a gap in a neighbouring day's files, only the
trains that ran wholly in the daytime are taken (rail_risk.passenger.daytime).
"""

import argparse
import time
from concurrent.futures import ProcessPoolExecutor
from datetime import date
from pathlib import Path

from rail_risk.ingest import pport_extract as P
from rail_risk.passenger import daytime as D
from rail_risk.passenger import history as R
from rail_risk.passenger import records as K

ROOT = Path("data/interim/pport")
REF = Path("data/interim/ref/tiploc_crs.parquet")


def one(job: tuple[date, str, Path]) -> int:
    day, kind, folder = job
    tmp = folder / f"{day}.building"
    if kind == "open":
        n = R.day_stops(ROOT, day, REF, tmp)
    else:
        with P.reading_split("fresh_test", "train_records"):
            if P.closed_days([day], "fresh_test"):
                raise PermissionError(f"{day} is kept for the next final test")
            only = D.daytime_trains(K.USED, day) if kind == "daytime" else None
            n = R.day_stops(K.USED, day, REF, tmp, only)
    tmp.rename(folder / f"{day}.parquet")
    return n


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--first", type=date.fromisoformat, default=date(2026, 7, 25))
    ap.add_argument("--folder", type=Path, default=K.FOLDER)
    ap.add_argument("--out", type=Path, default=R.HISTORY)
    args = ap.parse_args()
    t = time.monotonic()
    args.folder.mkdir(parents=True, exist_ok=True)
    jobs = [(d, k, args.folder) for d, k in K.open_days(args.first)]
    with ProcessPoolExecutor(4) as ex:
        n = sum(ex.map(one, jobs))
    got = K.rebuild(args.folder, args.out)
    size, took = args.out.stat().st_size / 1e6, time.monotonic() - t
    print(n, "arrivals", got, f"{size:.0f} MB", f"{took:.0f} s")


if __name__ == "__main__":
    main()

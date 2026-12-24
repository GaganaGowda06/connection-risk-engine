#!/usr/bin/env python3
"""Judge archive days before they are used, from the files on disk only.

    uv run python scripts/data_quality.py --start 2026-10-26 --end 2026-12-21

Writes reports/data_quality/days.csv. Exit code 1 when a day is not usable, so a scheduled run can
alert on it. Never opens a message, so it is safe on the unseen months.
"""

import argparse
import csv
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

from rail_risk import data_quality as Q

ROOTS = [
    Path("data/raw/darwin_archive"),
    Path("data/interim/loss_cache"),
    Path("data/raw/darwin_backfill"),
]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--start", type=date.fromisoformat, required=True)
    ap.add_argument("--end", type=date.fromisoformat, required=True)
    ap.add_argument("--out", type=Path, default=Path("reports/data_quality/days.csv"))
    args = ap.parse_args()
    if args.end < args.start:
        ap.error("--end is before --start")
    days = [args.start + timedelta(days=i) for i in range((args.end - args.start).days + 1)]
    files = Q.find_files(ROOTS, Q.with_neighbours(days))
    result = Q.judge(days, files, Q.reference_sizes(files))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(
            ["day", "verdict", "expected_hours", "intact_hours", "missing", "broken", "small"]
        )
        for q in result:
            lists = [
                " ".join(map(str, x)) for x in (q.missing_hours, q.broken_hours, q.small_hours)
            ]
            w.writerow([q.day, q.verdict, q.expected, q.present, *lists])
    counts = Counter(q.verdict for q in result)
    print(f"{len(days)} days: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())))
    for q in result:
        if q.verdict != "usable":
            print(q.day, q.verdict, f"{q.present}/{q.expected}", "small:", q.small_hours or "none")
    return int(any(q.verdict != "usable" for q in result))


if __name__ == "__main__":
    raise SystemExit(main())

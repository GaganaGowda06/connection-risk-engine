#!/usr/bin/env python3
"""Build the train board the passenger API replays.

uv run python scripts/build_board.py --start 2026-10-07 --end 2026-10-08
"""

import argparse
import time
from datetime import date
from pathlib import Path

from rail_risk.ingest.pport_extract import days_between
from rail_risk.passenger.board import build


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--start", type=date.fromisoformat, required=True)
    ap.add_argument("--end", type=date.fromisoformat, required=True)
    ap.add_argument("--root", type=Path, default=Path("data/interim/pport"))
    ap.add_argument("--out", type=Path, default=Path("data/interim/passenger/board.sqlite"))
    args = ap.parse_args()
    t = time.monotonic()
    n = build(args.root, days_between(args.start, args.end), args.out)
    print(n, f"{args.out.stat().st_size / 1e6:.0f} MB", f"{time.monotonic() - t:.1f} s")


if __name__ == "__main__":
    main()

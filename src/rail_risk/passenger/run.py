"""Serve the passenger API over a replayed day.

    python -m rail_risk.passenger.run --start 2026-10-08T04:00 --end 2026-10-08T23:00

Times are UTC. --at jumps to a minute of the day. The anchor is fixed here once, so every worker
shows the same minute.
"""

import argparse
import os
import time

import uvicorn

from rail_risk.passenger.clock import parse_utc


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--start", default="2026-10-08T04:00")
    ap.add_argument("--end", default="2026-10-08T23:00")
    ap.add_argument("--at", help="minute of the replay to begin at")
    ap.add_argument("--speed", type=float, default=1.0)
    ap.add_argument("--port", type=int, default=8020)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--workers", type=int, default=1)
    args = ap.parse_args()
    skip = parse_utc(args.at) - parse_utc(args.start) if args.at else 0
    if not 0 <= skip < parse_utc(args.end) - parse_utc(args.start):
        ap.error("--at must be inside the replay")
    os.environ.update(
        RAIL_CLOCK="replay",
        RAIL_REPLAY_START=args.start,
        RAIL_REPLAY_END=args.end,
        RAIL_REPLAY_ANCHOR=str(time.time() - skip / args.speed),
        RAIL_REPLAY_SPEED=str(args.speed),
    )
    uvicorn.run("rail_risk.passenger.api:app", host=args.host, port=args.port, workers=args.workers)


if __name__ == "__main__":
    main()

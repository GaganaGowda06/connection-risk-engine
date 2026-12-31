# ruff: noqa: E501
"""Serve the passenger site: over a replayed day, or live.

    python -m rail_risk.passenger.run --start 2026-10-08T04:00 --end 2026-10-08T23:00

Times are UTC. --at jumps to a minute of the day. The anchor is fixed here once, so every worker
shows the same minute.

    python -m rail_risk.passenger.run --live --go-live

runs the site at the real time with the feed beside it, adds each finished day to the train records,
watches itself, and sends alerts to closed phones when RAIL_SITE names the site's https address. A
part that stops is started again.
"""

import argparse
import os
import signal
import subprocess
import sys
import threading
import time

import uvicorn

from rail_risk.passenger.clock import parse_utc
from rail_risk.passenger.records import seed

TIMETABLE = "data/interim/passenger/timetable.sqlite"  # days to come, when it has been built
LIVE_BOARD = "data/interim/passenger/live.sqlite"
REFUSED = 2  # a part that says this has nothing to gain from trying again soon
REFUSED_WAIT_S = 300.0


def keep_running(parts: dict[str, list[str]], done: threading.Event, wait_s: float = 5.0, refused_s: float = REFUSED_WAIT_S) -> list:  # fmt: skip
    """Each part in its own process, started again if it stops, a little later every time."""
    running: dict[str, subprocess.Popen] = {}

    def mind(name: str, args: list[str]) -> None:
        wait = wait_s
        while not done.is_set():
            began = time.monotonic()
            running[name] = subprocess.Popen(args)  # noqa: S603  (our own modules)
            code = running[name].wait()
            if done.is_set():
                return
            # a refused sign-in can be the other side's trouble, so it is tried again, but slowly
            wait = refused_s if code == REFUSED else wait_s if time.monotonic() - began > 300 else min(wait * 2, 300)  # fmt: skip
            print(f"{name} stopped ({code}), starting again in {wait:.0f} s", file=sys.stderr)
            done.wait(wait)

    threads = [threading.Thread(target=mind, args=x, daemon=True) for x in parts.items()]
    for t in threads:
        t.start()

    def stop() -> None:
        done.set()
        for p in running.values():
            if p.poll() is None:
                p.send_signal(signal.SIGTERM)
        for t in threads:
            t.join(15)

    return [stop, running]


def site(args) -> None:
    """No log of requests: it would hold visitors' addresses beside where they are going."""
    uvicorn.run("rail_risk.passenger.api:app", host=args.host, port=args.port,
                workers=args.workers, access_log=False, server_header=False)  # fmt: skip


def serve_live(args) -> None:
    public = os.environ.get("RAIL_SITE", "").startswith("https://")
    if public and not (os.environ.get("RAIL_OPERATED_BY") and os.environ.get("RAIL_CONTACT")):
        sys.exit("A public site has to say who runs it: set RAIL_OPERATED_BY and RAIL_CONTACT.")
    os.environ["RAIL_CLOCK"] = "live"
    if not public:  # the timetable of days to come is not for a public site yet
        os.environ.setdefault("RAIL_TIMETABLE", TIMETABLE)
    board = os.environ.setdefault("RAIL_BOARD", LIVE_BOARD)
    os.environ.setdefault("RAIL_LEDGER", "")  # the recorded forecasts are of other days
    me = [sys.executable, "-m"]
    parts = {"feed": [*me, "rail_risk.passenger.feed", "live", "--go-live", "--board", board]}
    parts["records"] = [*me, "rail_risk.passenger.records", "nightly"]
    own = "127.0.0.1" if args.host == "0.0.0.0" else args.host  # noqa: S104
    parts["watch"] = [*me, "rail_risk.passenger.watch", "--site", f"http://{own}:{args.port}"]
    if public:
        parts["alerts"] = [*me, "rail_risk.passenger.push"]
    seed()
    # uvicorn sends itself the stop signal again once it has closed, which would end this process
    # before the feed is told, and a feed left behind keeps the board locked
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    stop, _ = keep_running(parts, threading.Event())
    try:
        site(args)
    finally:
        stop()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--start", default="2026-10-08T04:00")
    ap.add_argument("--end", default="2026-10-08T23:00")
    ap.add_argument("--at", help="minute of the replay to begin at")
    ap.add_argument("--speed", type=float, default=1.0)
    ap.add_argument("--port", type=int, default=8020)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--workers", type=int, default=1)
    ap.add_argument("--live", action="store_true", help="the real time and the live feed")
    ap.add_argument("--go-live", action="store_true", help="really connect to the feed")
    args = ap.parse_args()
    if args.live:
        if not args.go_live:
            ap.error(
                "--live shows today's trains, which are kept for the next final test: add --go-live once that is agreed"
            )
        return serve_live(args)
    skip = parse_utc(args.at) - parse_utc(args.start) if args.at else 0
    if not 0 <= skip < parse_utc(args.end) - parse_utc(args.start):
        ap.error("--at must be inside the replay")
    os.environ.setdefault("RAIL_TIMETABLE", TIMETABLE)
    os.environ.update(
        RAIL_CLOCK="replay",
        RAIL_REPLAY_START=args.start,
        RAIL_REPLAY_END=args.end,
        RAIL_REPLAY_ANCHOR=str(time.time() - skip / args.speed),
        RAIL_REPLAY_SPEED=str(args.speed),
    )
    site(args)


if __name__ == "__main__":
    main()

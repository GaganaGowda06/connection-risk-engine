"""The site looks at itself once a minute and says when something is wrong, and when it is over.

    python -m rail_risk.passenger.watch --site http://127.0.0.1:8020

Each change goes to logs/passenger_alerts.log, or to RAIL_WATCH_LOG, on a Mac to a notification,
and as plain text to RAIL_WATCH_URL when that is set, such as a private topic at ntfy.sh. A fault
has to last two looks, so a restart that takes seconds stays quiet.
"""

import argparse
import os
import shutil
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx

LOG = Path(os.environ.get("RAIL_WATCH_LOG", "logs/passenger_alerts.log"))
SLOW_S = 2.0  # GOAL.md test 9
MIN_FREE_GB = 3
OUTSIDE = os.environ.get("RAIL_WATCH_URL", "")
EVERY_S = 60


def faults(site: str, get=httpx.get) -> dict[str, str]:
    """What is wrong now: a short name for each fault, and the words for a person."""
    out = {}
    free = shutil.disk_usage(".").free / 1e9
    if free < MIN_FREE_GB:
        out["disk"] = f"Only {free:.1f} GB of disk space is left."
    try:
        began = time.monotonic()
        s = get(f"{site}/api/status", timeout=10).raise_for_status().json()
        get(f"{site}/api/network", timeout=20).raise_for_status()
        took = time.monotonic() - began
        if s["stale"]:
            out["stale"] = f"The train data has stopped: {s['stale_reason']}."
        if s["partial"] and not s.get("filled"):
            out["partial"] = "Some of today's trains are missing: the feed began after midnight."
        if took > SLOW_S:
            out["slow"] = "The site is slow to answer."
    except (httpx.HTTPError, ValueError, KeyError) as e:
        out["down"] = f"The site did not answer properly ({type(e).__name__})."
    return out


class Watch:
    """Remembers what it has said, so each fault is told once and its end once."""

    def __init__(self) -> None:
        self.seen: dict[str, str] = {}
        self.told: dict[str, str] = {}

    def look(self, now: dict[str, str]) -> list[str]:
        out = [t for k, t in now.items() if k in self.seen and k not in self.told]
        over = [k for k in self.told if k not in now]
        self.told.update({k: t for k, t in now.items() if k in self.seen and k not in self.told})
        out += [f"Over: {self.told.pop(k)}" for k in over]
        self.seen = now
        return out


def tell(words: list[str], log: Path = LOG) -> None:
    log.parent.mkdir(parents=True, exist_ok=True)
    at = datetime.now(UTC).isoformat(timespec="seconds")
    with log.open("a") as f:
        f.writelines(f"{at} {w}\n" for w in words)
    print("\n".join(words), file=sys.stderr, flush=True)
    if OUTSIDE:
        try:
            httpx.post(OUTSIDE, content="\n".join(words).encode(), timeout=10).raise_for_status()
        except httpx.HTTPError as e:  # the address is a secret, so only the kind of error is said
            print(f"The message could not be sent out ({type(e).__name__}).", file=sys.stderr)
    if sys.platform == "darwin":
        script = "on run argv\ndisplay notification (item 1 of argv) with title (item 2 of argv)\nend run"  # noqa: E501
        cmd = ["/usr/bin/osascript", "-e", script, " ".join(words)[:200], "Train site"]
        subprocess.run(cmd, check=False)  # noqa: S603


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--site", required=True)
    a = ap.parse_args()
    w = Watch()
    while True:
        time.sleep(EVERY_S)
        if words := w.look(faults(a.site)):
            tell(words)


if __name__ == "__main__":
    main()

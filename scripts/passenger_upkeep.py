#!/usr/bin/env python3
# ruff: noqa: E501
"""Upkeep of the change model behind the passenger site.

    uv run python scripts/passenger_upkeep.py score [--day D ...]   # daily accuracy, one file a day
    uv run python scripts/passenger_upkeep.py check [--site URL] [--notify]
    uv run python scripts/passenger_upkeep.py retrain               # fit, scorecard, promote if better
    uv run python scripts/passenger_upkeep.py promote RUN
    uv run python scripts/passenger_upkeep.py rollback

check exits with 1 when something needs a person and appends it to logs/passenger_alerts.log.
Only validation days are scored: later days stay locked until the final test.
"""

import argparse
import json
import subprocess
import sys
from datetime import UTC, date, datetime
from pathlib import Path

from rail_risk.baselines.split import network_split
from rail_risk.passenger import upkeep as U
from rail_risk.passenger.score import Scorer


def run_script(name: str, *args: str) -> None:
    subprocess.run([sys.executable, f"scripts/{name}.py", *args], check=True)  # noqa: S603


def score(days: list[date] | None) -> None:
    U.refresh_widths(U.served())  # each station's range follows its last seven days
    sc = Scorer(U.MODELS / f"{U.served()}.joblib", U.GUARD)
    for d in days or network_split()[0].validation:
        r = U.score_day(sc, d)
        U.write_json(U.REPORTS / "daily" / f"{d}.json", r)
        print(json.dumps(r))


def check(site: str | None, notify: bool) -> int:
    found = U.check(site)
    at = datetime.now(UTC).isoformat(timespec="seconds")
    Path("logs").mkdir(exist_ok=True)
    with Path("logs/passenger_alerts.log").open("a") as f:
        for a in found:
            f.write(f"{at} {a}\n")
    print("\n".join(found) or "All well.")
    if found and notify and sys.platform == "darwin":
        script = "on run argv\ndisplay notification (item 1 of argv) with title (item 2 of argv)\nend run"
        text = " ".join(found)[:200]
        cmd = ["/usr/bin/osascript", "-e", script, text, "Rail site needs a look"]
        subprocess.run(cmd, check=False)  # noqa: S603
    return int(bool(found))


def retrain() -> None:
    before = {p.name for p in U.MODELS.glob("*.joblib")}
    run_script("passenger_build_pairs")
    run_script("passenger_fit")
    (new,) = {p.name for p in U.MODELS.glob("*.joblib")} - before
    run = new.removesuffix(".joblib")
    run_script("passenger_scorecard", run)
    print(json.dumps(U.promote(run)))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    sub = ap.add_subparsers(dest="do", required=True)
    s = sub.add_parser("score")
    s.add_argument("--day", nargs="*", type=date.fromisoformat)
    c = sub.add_parser("check")
    c.add_argument("--site")
    c.add_argument("--notify", action="store_true", help="also show a Mac notification")
    sub.add_parser("retrain")
    sub.add_parser("promote").add_argument("run")
    sub.add_parser("rollback")
    a = ap.parse_args()
    try:
        if a.do == "check":
            return check(a.site, a.notify)
        if a.do == "score":
            score(a.day)
        elif a.do == "retrain":
            retrain()
        elif a.do == "promote":
            print(json.dumps(U.promote(a.run)))
        else:
            print("Serving", U.rollback())
    except U.Refused as e:
        print(e, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

# ruff: noqa: E501
"""Keep each train's record up to date: every night, add the day that has just ended.

    python -m rail_risk.passenger.records add --day 2026-10-16 --board FILE
    python -m rail_risk.passenger.records nightly

A day is added from the live board, and only when the board heard the whole of it: with an hour
missing, trains that ran would be left out while cancelled ones stay in. Days kept for the next
final test are never added.
"""

import argparse
import json
import os
import shutil
import sqlite3
import sys
import time
from datetime import UTC, date, datetime, timedelta
from datetime import time as clock_time
from pathlib import Path

import pandas as pd

from rail_risk.ingest import pport_extract as P
from rail_risk.logging import get_logger
from rail_risk.passenger import history as R
from rail_risk.passenger import past as H
from rail_risk.passenger import platforms as L
from rail_risk.passenger.clock import LONDON

FOLDER = Path(os.environ.get("RAIL_RECORDS", "data/interim/passenger/records"))
PAST = Path(os.environ.get("RAIL_PAST", "data/interim/passenger/past.sqlite"))
HISTORY = Path(os.environ.get("RAIL_HISTORY", R.HISTORY))
PLATFORMS = Path(os.environ.get("RAIL_PLATFORMS", L.PLATFORMS))
LIVE_BOARD = Path(os.environ.get("RAIL_BOARD", "data/interim/passenger/live.sqlite"))
MOST_DAYS = 150  # about five months; older days say little about today's timetable
DAY_ENDS = 4  # the last trains of a day run until 4 in the morning
MAX_QUIET_MIN = 15
ADD_AT = clock_time(DAY_ENDS, 20)


USED = Path("data/interim/final/pport")  # the days the final test has used
RESULTS = Path("reports/final_test/results.json")


def open_days(first: date) -> list[tuple[date, str]]:
    """(day, kind) of every recorded day that may be read. A used day is `full`, or `daytime` when
    a neighbouring day's files have a gap (rail_risk.passenger.daytime)."""
    from rail_risk.baselines.split import network_split

    s, _ = network_split()
    days = [(d, "open") for d in (*s.train, *s.validation, *s.test)]
    groups = json.loads(RESULTS.read_text())["groups"]
    days += [(date.fromisoformat(d), k) for k in ("full", "daytime") for d in groups[k]["days"]]
    return sorted(x for x in days if x[0] >= first)


def hub_places() -> list[str]:
    from rail_risk.connections import build as B

    hubs = B.load_config(Path("config/passenger.yaml"))["hubs"]
    tc = pd.read_parquet("data/interim/ref/tiploc_crs.parquet")
    return sorted(tc[tc["crs"].isin(hubs)]["tiploc"].unique())


class NotWhole(ValueError):
    """The board did not hear the whole day."""


def kept(day: date) -> bool:
    """Is the day waiting for the next final test?"""
    from rail_risk.ingest import darwin_pport as D

    return D.split_for(day, D.load_stage1_config()) == "fresh_test" and day > P.USED_THROUGH


def _uk(day: date, hour: int) -> int:
    return int(datetime.combine(day, clock_time(hour), LONDON).timestamp())


def heard(con: sqlite3.Connection, day: date) -> None:
    """Refuse a day with a silence in it. The feed says something every minute, day and night."""
    a, z = _uk(day, 1) // 60, _uk(day + timedelta(days=1), DAY_ENDS) // 60
    r = con.execute("SELECT m FROM minutes WHERE m BETWEEN ? AND ? ORDER BY m", (a, z))
    at = [a, *(m for (m,) in r), z]
    gap, since = max((y - x, x) for x, y in zip(at, at[1:], strict=False))
    if gap > MAX_QUIET_MIN:
        t = datetime.fromtimestamp(since * 60, UTC)
        raise NotWhole(f"{day}: nothing was heard for {gap} minutes from {t:%d %b %H:%M} UTC")


def board_stops(board: Path, day: date, dest: Path) -> int:
    """history.day_stops, from the live board instead of the archive's files."""
    con = sqlite3.connect(f"file:{board}?mode=ro", uri=True)
    try:
        heard(con, day)
        ours = (f"{day:%Y%m%d}", f"{day + timedelta(days=1):%Y%m%d}")
        # in SQLite the other columns of a max() come from the row that holds it
        calls = pd.read_sql("SELECT rid, crs, tpl, arr, cancelled AS gone, max(seen) FROM calls WHERE rid >= ? AND rid < ? AND arr IS NOT NULL GROUP BY rid, tpl, arr", con, params=ours)  # fmt: skip
        acts = pd.read_sql("SELECT rid, tpl, arr, max(actual) AS act FROM events WHERE rid >= ? AND rid < ? AND event = 'arr' AND actual IS NOT NULL GROUP BY rid, tpl, arr", con, params=ours)  # fmt: skip
        trains = pd.read_sql("SELECT rid, toc, headcode, max(seen) FROM trains WHERE rid >= ? AND rid < ? GROUP BY rid", con, params=ours)  # fmt: skip
        gone = pd.read_sql("SELECT rid, cancel_reason AS why_gone, max(seen) FROM trains WHERE rid >= ? AND rid < ? AND cancel_reason IS NOT NULL GROUP BY rid", con, params=ours)  # fmt: skip
        late = pd.read_sql("SELECT rid, reason AS why_late, max(t) FROM whys WHERE rid >= ? AND rid < ? GROUP BY rid", con, params=ours)  # fmt: skip
    finally:
        con.close()
    x = calls[calls["crs"].notna()].merge(trains[["rid", "toc", "headcode"]], on="rid")
    x = x.merge(acts, on=["rid", "tpl", "arr"], how="left")
    x = x.merge(gone[["rid", "why_gone"]], on="rid", how="left")
    x = x.merge(late[["rid", "why_late"]], on="rid", how="left")
    off = x["gone"].astype(bool)
    x = x[off | ((x["act"] - x["arr"]).abs() <= 43200)]
    off = x["gone"].astype(bool)
    at = pd.to_datetime(x["arr"], unit="s", utc=True).dt.tz_convert("Europe/London")
    out = pd.DataFrame(
        {
            "crs": x["crs"], "hm": at.dt.strftime("%H:%M"), "toc": x["toc"],
            "headcode": x["headcode"], "day": day, "gone": off, "rid": x["rid"],
            "late": ((x["act"] - x["arr"]) / 60).round().where(~off, R.GONE).astype(int),
            "why": x["why_gone"].where(off, x["why_late"]).fillna(0).astype(int),
        }
    ).sort_values(["gone", "rid"])  # fmt: skip
    out = out.drop_duplicates(["crs", "hm", "toc", "headcode"]).drop(columns=["gone", "rid"])
    out.to_parquet(dest, index=False)
    return len(out)


def board_runs(board: Path, day: date, tpls: list[str]) -> list[tuple]:
    """past.day_runs, from the live board."""
    con = sqlite3.connect(f"file:{board}?mode=ro", uri=True)
    ours = (f"{day:%Y%m%d}", f"{day + timedelta(days=1):%Y%m%d}")
    at = ",".join("?" * len(tpls))
    out = []
    for side in ("arr", "dep"):
        out += con.execute(
            f"""WITH c AS (SELECT rid, tpl, {side} AS plan, cancelled, max(seen) FROM calls
                  WHERE rid >= ? AND rid < ? AND tpl IN ({at}) AND {side} IS NOT NULL GROUP BY rid, tpl, {side}),
                d AS (SELECT rid, tpl, {side} AS plan, max(actual) AS act FROM events
                  WHERE rid >= ? AND rid < ? AND tpl IN ({at}) AND event = '{side}' AND actual IS NOT NULL GROUP BY rid, tpl, {side}),
                t AS (SELECT rid, toc, headcode, max(seen) FROM trains WHERE rid >= ? AND rid < ? GROUP BY rid)
                SELECT tpl, '{side}', plan, toc, headcode, plan, CASE WHEN abs(act - plan) <= 43200 THEN act END, cancelled
                FROM c JOIN t USING (rid) LEFT JOIN d USING (rid, tpl, plan)""",  # noqa: S608
            (*ours, *tpls, *ours, *tpls, *ours),
        ).fetchall()
    con.close()

    def hm(t: int) -> str:
        return datetime.fromtimestamp(t, LONDON).strftime("%H:%M")

    return [(a, b, hm(t), toc, hc, str(day), p, act, int(x or 0)) for a, b, t, toc, hc, p, act, x in out]  # fmt: skip


def rebuild(folder: Path, out: Path) -> dict:
    """The site's file from the days in the folder, newest MOST_DAYS of them."""
    files = sorted(folder.glob("*.parquet"))[-MOST_DAYS:]
    return R.pack(files, [date.fromisoformat(f.stem) for f in files], out)


def add(board: Path, day: date, folder: Path = FOLDER, out: Path = HISTORY, past: Path | None = None, plats: Path | None = None) -> dict:  # fmt: skip
    if kept(day):
        raise PermissionError(f"{day} is kept for the next final test")
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / f"{day}.building"
    n = board_stops(board, day, tmp)
    tmp.rename(folder / f"{day}.parquet")
    got = {"day": str(day), "stops": n, **rebuild(folder, out)}
    if past and past.exists() and (rows := board_runs(board, day, hub_places())):
        got["change_days"] = H.add_runs(rows, past, MOST_DAYS)
    if plats and plats.exists():
        got["platforms"] = L.add_day(board, day, plats)
    return got


def seed() -> None:
    """On a server the built files are read-only: the ones that grow start as copies of them."""
    home = Path("data/interim/passenger")
    for here in (HISTORY, PAST, PLATFORMS):
        start = home / here.name
        if not here.exists() and start.exists():
            here.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(start, here)
    if not FOLDER.exists() and (home / "records").exists():
        shutil.copytree(home / "records", FOLDER)


def nightly(now=time.time, sleep=time.sleep) -> None:
    """Once a night, after the last trains and before the board lets the day go."""
    log, done = get_logger("records"), None
    while True:
        t = datetime.fromtimestamp(now(), LONDON)
        day = t.date() - timedelta(days=1)
        if t.time() >= ADD_AT and done != day:
            try:
                log.info("day_added", **add(LIVE_BOARD, day, past=PAST, plats=PLATFORMS))
            except (PermissionError, NotWhole) as e:
                log.info("day_not_added", why=str(e))
            done = day
        sleep(60)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("do", choices=["add", "nightly"])
    ap.add_argument("--day", type=date.fromisoformat)
    ap.add_argument("--board", type=Path, default=LIVE_BOARD)
    ap.add_argument("--folder", type=Path, default=FOLDER)
    ap.add_argument("--out", type=Path, default=HISTORY)
    ap.add_argument("--past", type=Path, help="the file of past changes to add the day to")
    ap.add_argument("--platforms", type=Path, help="the file of usual platforms to add the day to")
    a = ap.parse_args()
    if a.do == "nightly":
        nightly()
    if a.day is None:
        ap.error("add needs --day")
    print(add(a.board, a.day, a.folder, a.out, a.past, a.platforms))
    return 0


if __name__ == "__main__":
    sys.exit(main())

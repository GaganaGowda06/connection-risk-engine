#!/usr/bin/env python3
# ruff: noqa: E501
"""The platform each train usually uses, and how often that turns out right.

uv run python scripts/passenger_platforms.py [--check]

Reads the same open days as scripts/passenger_history.py. `--check` predicts each day from
1 October on from the days before it and writes reports/passenger/platforms.json.
"""

import argparse
import json
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor
from datetime import date
from pathlib import Path

import duckdb

from rail_risk.ingest import pport_extract as P
from rail_risk.passenger import daytime as D
from rail_risk.passenger import platforms as L
from rail_risk.passenger import records as K

ROOT = Path("data/interim/pport")
REPORT = Path("reports/passenger/platforms.json")
BIG = {"EUSTON": "London Euston", "PADTON": "London Paddington", "KNGX": "London Kings Cross", "BHAMNWS": "Birmingham New Street",
       "LEEDS": "Leeds", "MNCRPIC": "Manchester Piccadilly", "WATRLMN": "London Waterloo", "EDINBUR": "Edinburgh", "RDNGSTN": "Reading", "YORK": "York"}  # fmt: skip  # noqa: E501


def one(job: tuple[date, str, Path]) -> None:
    day, kind, folder = job
    dest = folder / f"{day}.parquet"
    if kind == "open":
        return L.day_platforms(ROOT, day, dest)
    with P.reading_split("fresh_test", "train_records"):
        if P.closed_days([day], "fresh_test"):
            raise PermissionError(f"{day} is kept for the next final test")
        only = D.daytime_trains(K.USED, day) if kind == "daytime" else None
        L.day_platforms(K.USED, day, dest, only)


def check(folder: Path, first: str = "2026-10-01") -> dict:
    """One stop in 20, each predicted from the days before it only."""
    con = duckdb.connect()
    con.execute("SET memory_limit='4GB'; SET threads=4")
    con.execute(f"CREATE TABLE a AS SELECT *, row_number() OVER () AS i FROM read_parquet('{folder}/*.parquet')")  # noqa: S608,E501  # fmt: skip
    con.execute(f"CREATE TABLE q AS SELECT * FROM a WHERE day >= DATE '{first}' AND hash(i) % 20 = 0")  # noqa: S608,E501  # fmt: skip
    con.execute(f"""CREATE TABLE s AS WITH g AS (
            SELECT q.i, q.tpl, q.plat, b.plat AS was, count(DISTINCT b.day) AS n FROM q JOIN a b
            ON q.tpl = b.tpl AND q.hm = b.hm AND q.toc = b.toc AND q.headcode = b.headcode
            AND b.day < q.day AND b.day >= q.day - {L.BACK_DAYS} GROUP BY ALL)
        SELECT i, any_value(tpl) AS tpl, any_value(plat) = arg_max(was, n) AS hit, max(n) / sum(n) AS part
        FROM g GROUP BY i HAVING sum(n) >= {L.MIN_DAYS}""")  # noqa: S608
    asked = con.execute("SELECT count(*) FROM q").fetchone()[0]
    said, right = con.execute("SELECT count(*), avg(hit::INT) FROM s WHERE part >= ?", [L.SURE]).fetchone()  # noqa: E501  # fmt: skip
    bands = con.execute("SELECT least(floor(part * 10), 9) / 10 AS lo, count(*), avg(hit::INT) FROM s WHERE part >= ? GROUP BY 1 ORDER BY 1", [L.SURE]).fetchall()  # noqa: E501  # fmt: skip
    big = con.execute("SELECT tpl, avg((part >= ?)::INT), avg(hit::INT) FILTER (part >= ?) FROM s GROUP BY 1", [L.SURE, L.SURE]).fetchall()  # noqa: E501  # fmt: skip
    r = lambda x: round(float(x), 3)  # noqa: E731
    return {
        "from": first, "stops_asked": asked, "share_told": r(said / asked), "share_right": r(right),
        "by_share_of_past_days": [{"from": lo, "stops": n, "right": r(h)} for lo, n, h in bands],
        "big_stations": {BIG[t]: {"told": r(a), "right": r(b)} for t, a, b in sorted(big) if t in BIG},
    }  # fmt: skip


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--first", type=date.fromisoformat, default=date(2026, 8, 15))
    ap.add_argument("--out", type=Path, default=L.PLATFORMS)
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    t = time.monotonic()
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        with ProcessPoolExecutor(4) as ex:
            list(ex.map(one, [(d, k, folder) for d, k in K.open_days(a.first)]))
        print(
            L.pack(sorted(folder.glob("*.parquet")), a.out), f"{a.out.stat().st_size / 1e6:.0f} MB"
        )  # noqa: E501
        if a.check:
            got = check(folder)
            REPORT.write_text(json.dumps(got, indent=2) + "\n")
            print(json.dumps(got))
    print(f"{time.monotonic() - t:.0f} s")


if __name__ == "__main__":
    main()

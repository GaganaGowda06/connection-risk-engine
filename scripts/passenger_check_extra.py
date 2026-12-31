#!/usr/bin/env python3
# ruff: noqa: E501, S311, S608
"""Does the chance of a change stay honest when somebody asks for more time than the official one?

uv run python scripts/passenger_check_extra.py   (about a minute, six processes)

Takes changes on the recorded board of 7 and 8 October 2026, adds 0, 5, 10 or 15 minutes to the
official time, and compares each stated chance with whether that much time was really there. Writes
reports/passenger/extra_time.json.
"""

import json
import os
import random
import time
from concurrent.futures import ProcessPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

import duckdb
import numpy as np

REPORT = Path("reports/passenger/extra_time.json")
EXTRA = (0, 5, 10, 15)
PARTS = 6
TIMES = [f"2026-10-0{d}T{h:02d}:10" for d in (7, 8) for h in range(6, 21)]


def part(n: int) -> list[tuple[int, float, bool]]:
    os.environ.update(RAIL_CLOCK="replay", RAIL_REPLAY_START="2026-10-07T04:00", RAIL_REPLAY_END="2026-10-08T22:00", RAIL_REPLAY_ANCHOR=str(time.time()), RAIL_LEDGER="")  # fmt: skip
    from rail_risk.passenger import api as A

    b, sc, rng = A.board(), A.scorer(), random.Random(n)
    places = duckdb.sql("SELECT tiploc, crs FROM 'data/interim/ref/tiploc_crs.parquet'").fetchall()

    def near(crs, tpl, ev, lo, hi, most=None):
        rows = b.con.execute(
            f"SELECT DISTINCT rid, {ev} FROM visits WHERE crs = ? AND {ev} BETWEEN ? AND ? ORDER BY 1, 2",
            (crs, lo, hi),
        ).fetchall()
        rows = rng.sample(rows, min(most or len(rows), len(rows)))
        done = [
            (
                r,
                p,
                b.con.execute(
                    f"SELECT max(actual) FROM events WHERE rid = ? AND tpl = ? AND event = '{ev}' AND {ev} = ?",
                    (r, tpl, p),
                ).fetchone()[0],
            )
            for r, p in rows
        ]
        return [x for x in done if x[2]]

    out = []
    for at in TIMES[n::PARTS]:
        now = int(datetime.fromisoformat(at).replace(tzinfo=UTC).timestamp())
        pairs, was = [], []
        for tpl, crs in places:
            if crs not in sc.hubs:
                continue
            ins = near(crs, tpl, "arr", now - 600, now + 3600, 12)
            outs = near(crs, tpl, "dep", now + 600, now + 7200)
            toc = {
                r[0]: b.con.execute(
                    "SELECT toc FROM trains WHERE rid = ? LIMIT 1", (r[0],)
                ).fetchone()
                for r in (*ins, *outs)
            }
            some = [
                (x, y)
                for x in ins
                for y in outs
                if x[0] != y[0] and 0 < y[1] - x[1] <= 2400 and toc[x[0]] and toc[y[0]]
            ]
            for x, y in rng.sample(some, min(8, len(some))):
                need = A.official_minutes(crs, toc[x[0]][0], toc[y[0]][0])
                for e in EXTRA:
                    if need is not None and (need + e) * 60 <= y[1] - x[1]:
                        pairs.append(
                            {
                                "in_rid": x[0],
                                "out_rid": y[0],
                                "hub": crs,
                                "tpl": tpl,
                                "mct_min": need + e,
                            }
                        )
                        was.append((e, x[2] + (need + e) * 60 <= y[2]))
        for s, (e, ok) in zip(sc.score(b, pairs, now) if pairs else [], was, strict=True):
            if s and not s["arrived"]:
                out.append((e, 1 - s["p_miss"], ok))
    return out


def main() -> None:
    with ProcessPoolExecutor(PARTS) as ex:
        a = np.array([r for rows in ex.map(part, range(PARTS)) for r in rows], float)
    got = {}
    for e in EXTRA:
        p, ok = a[a[:, 0] == e][:, 1], a[a[:, 0] == e][:, 2]
        band = np.minimum((p * 10).astype(int), 9)
        ece = sum(
            abs(p[band == k].mean() - ok[band == k].mean()) * (band == k).mean()
            for k in range(10)
            if (band == k).any()
        )
        got[str(e)] = {"changes": len(p), "said": round(float(p.mean()), 3), "made": round(float(ok.mean()), 3),
                       "ece": round(float(ece), 3), "brier": round(float(((p - ok) ** 2).mean()), 3)}  # fmt: skip
    REPORT.write_text(
        json.dumps({"days": ["2026-10-07", "2026-10-08"], "by_extra_minutes": got}, indent=2) + "\n"
    )
    print(json.dumps(got, indent=1))


if __name__ == "__main__":
    main()

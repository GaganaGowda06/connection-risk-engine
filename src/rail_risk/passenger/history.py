# ruff: noqa: E501, S608  (table names and paths are ours; request values are always bound parameters)
"""Each train's own record: how late it reached a stop on past days, when it was cancelled, and why.

A train is the same one from day to day when it has the same operator, headcode and planned arrival
time at the stop. The table holds one row per train and stop, with its days packed together, so
75 days of every stop in the country stay small. Past days are read through the split guard, and a
look-up only uses days before the day asked about.
"""

import os
import sqlite3
import zlib
from collections import Counter
from datetime import date
from functools import lru_cache
from pathlib import Path

import duckdb
import numpy as np
import yaml

from rail_risk.ingest.pport_extract import train_pool_view
from rail_risk.passenger.past import day_kind

REASONS = Path("config/rail_reasons.yaml")
HISTORY = Path("data/interim/passenger/history.sqlite")
DAY = np.dtype([("day", "u1"), ("late", "<i2"), ("why", "<u2")])
GONE = 9999  # stands for a cancelled day in `late`
MIN_DAYS = 8
STRIP = 20
ON_TIME_MIN, VERY_LATE_MIN = 5, 15  # under 5 minutes late is on time, as the industry counts it


@lru_cache(maxsize=1)
def reasons() -> dict:
    return yaml.safe_load(REASONS.read_text())


def words(code: int | None) -> str | None:
    """What the train company said. None when it said nothing or used a code we can't name."""
    return reasons()["reasons"].get(code)


def is_crew(code: int | None) -> bool:
    return code in reasons()["crew"]


def day_stops(root: Path, day: date, stations: Path, dest: Path, only: set[str] | None = None) -> int:  # fmt: skip
    """Every planned arrival of one day with how late it was, as a Parquet file at `dest`. `only`
    names the trains to take from a day whose files have a gap."""
    con = duckdb.connect()
    con.execute("SET TimeZone='UTC'; SET memory_limit='2GB'; SET threads=2")
    for v, t, cols in (
        ("s", "schedules", ["rid", "toc", "train_id", "is_passenger", "train_cat", "cancel_reason", "message_time"]),
        ("p", "schedule_points", ["rid", "tpl", "pt_arr", "cancelled", "message_time"]),
        ("a", "stop_actuals", ["rid", "tpl", "event", "pt_arr", "actual"]),
        ("u", "stop_updates", ["rid", "loc_late_reason", "ts_late_reason", "message_time"]),
    ):  # fmt: skip
        if v == "a" and not (root / t / f"service_date={day}").exists():
            t = "stop_updates"  # where the table of arrivals is made from
        if not train_pool_view(con, root, v, t, cols, [day]):
            raise ValueError(f"no {t} for {day}")
    con.execute("CREATE TEMP TABLE chosen (rid TEXT)")
    if only is not None:
        con.execute("INSERT INTO chosen SELECT unnest(?)", [sorted(only)])
    some = "" if only is None else "AND rid IN (SELECT rid FROM chosen)"
    con.execute(f"""COPY (
        WITH f AS (SELECT rid, any_value(toc) AS toc, any_value(train_id) AS headcode,
                     arg_max(cancel_reason, message_time) FILTER (cancel_reason IS NOT NULL) AS why_gone FROM s
                   WHERE is_passenger AND coalesce(train_cat, '') NOT IN ('BR', 'BS', 'SS') {some} GROUP BY rid),
        st AS (SELECT tiploc AS tpl, any_value(crs) AS crs FROM '{stations}' WHERE crs IS NOT NULL GROUP BY tiploc),
        c AS (SELECT rid, tpl, pt_arr, arg_max(cancelled, message_time) AS gone FROM p WHERE pt_arr IS NOT NULL GROUP BY ALL),
        d AS (SELECT rid, tpl, pt_arr, max(actual) AS act FROM a WHERE event = 'arr' GROUP BY ALL),
        w AS (SELECT rid, arg_max(coalesce(ts_late_reason, loc_late_reason), message_time) AS why_late FROM u
              WHERE coalesce(ts_late_reason, loc_late_reason) IS NOT NULL GROUP BY rid)
        SELECT st.crs, strftime(timezone('Europe/London', c.pt_arr), '%H:%M') AS hm, f.toc, f.headcode, DATE '{day}' AS day,
               CASE WHEN c.gone THEN {GONE} ELSE round(epoch(d.act - c.pt_arr) / 60) END::INT AS late,
               coalesce(CASE WHEN c.gone THEN f.why_gone ELSE w.why_late END, 0)::INT AS why
        FROM c JOIN f USING (rid) JOIN st USING (tpl) LEFT JOIN d USING (rid, tpl, pt_arr) LEFT JOIN w USING (rid)
        WHERE c.gone OR abs(epoch(d.act - c.pt_arr)) <= 43200
        QUALIFY row_number() OVER (PARTITION BY st.crs, hm, f.toc, f.headcode ORDER BY c.gone, rid) = 1
    ) TO '{dest}' (FORMAT parquet)""")
    n = con.execute(f"SELECT count(*) FROM read_parquet('{dest}')").fetchone()[0]
    con.close()
    return n


PARTS = 16


def pack(files: list[Path], days: list[date], dest: Path) -> dict:
    """One row per train and stop. Trains seen on fewer than MIN_DAYS days are left out."""
    con = duckdb.connect()
    con.execute("SET memory_limit='1GB'; SET threads=2; SET preserve_insertion_order=false")
    con.execute(f"SET temp_directory='{dest.parent / 'history.tmp'}'")
    names = ", ".join(f"'{f}'" for f in files)
    tmp = dest.with_suffix(".building")
    tmp.unlink(missing_ok=True)
    out = sqlite3.connect(tmp)
    out.execute("PRAGMA journal_mode=OFF")
    out.execute("CREATE TABLE days (i INTEGER PRIMARY KEY, day TEXT)")
    out.executemany("INSERT INTO days VALUES (?,?)", [(i, str(d)) for i, d in enumerate(days)])
    out.execute(
        "CREATE TABLE history (crs TEXT, hm TEXT, toc TEXT, headcode TEXT, days BLOB, "
        "PRIMARY KEY (crs, hm, toc, headcode)) WITHOUT ROWID"
    )
    at = {(d - days[0]).days: i for i, d in enumerate(days)}
    # a part of the stations at a time: lists of every train at once need 4 GB
    n = sum(_pack_part(con, out, names, days[0], at, k) for k in range(PARTS))
    out.commit()
    out.close()
    con.close()
    os.replace(tmp, dest)
    return {"trains_and_stops": n, "days": len(days)}


def _pack_part(con, out: sqlite3.Connection, names: str, first: date, at: dict, part: int) -> int:
    cur = con.execute(f"""
        SELECT crs, hm, toc, headcode, list(datediff('day', DATE '{first}', day)), list(late), list(why)
        FROM read_parquet([{names}]) WHERE headcode IS NOT NULL AND hash(crs) % {PARTS} = {part}
        GROUP BY ALL HAVING count(*) >= {MIN_DAYS}""")
    n = 0
    while rows := cur.fetchmany(20_000):
        ready = []
        for crs, hm, toc, hc, gaps, late, why in rows:
            a = np.zeros(len(gaps), DAY)
            a["day"] = [at[g] for g in gaps]
            a["late"] = np.minimum(late, GONE)
            a["why"] = why
            a.sort(order="day")
            # a column at a time packs far smaller than a day at a time
            raw = b"".join(a[k].tobytes() for k in DAY.names)
            ready.append((crs, hm, toc, hc, zlib.compress(raw, 9)))
        out.executemany("INSERT INTO history VALUES (?,?,?,?,?)", ready)
        n += len(ready)
    return n


SAME_TRAIN_MIN = 10  # a train moved by no more than this is still that train


class History:
    def __init__(self, path: Path):
        self.con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, check_same_thread=False)
        self.days = [r[0] for r in self.con.execute("SELECT day FROM days ORDER BY i")]
        self.kinds = [day_kind(d) for d in self.days]

    def past(self, crs: str, hm: str, toc: str, headcode: str, before: str) -> list[tuple]:
        """(day, minutes late or GONE, reason code) on earlier days of the same kind, oldest first."""
        r = self.con.execute(
            "SELECT days FROM history WHERE crs = ? AND hm = ? AND toc = ? AND headcode = ?",
            (crs, hm, toc, headcode),
        ).fetchone()
        if r is None:
            return []
        raw = zlib.decompress(r[0])
        n, i, cols = len(raw) // DAY.itemsize, 0, []
        for k in DAY.names:
            size = DAY[k].itemsize * n
            cols.append(np.frombuffer(raw[i : i + size], DAY[k]).tolist())
            i += size
        kind = day_kind(before)
        return [
            (self.days[d], late, why)
            for d, late, why in zip(*cols, strict=True)
            if self.days[d] < before and self.kinds[d] == kind
        ]

    def usual_time(self, crs: str, hm: str, toc: str, headcode: str) -> str | None:
        """When this train is usually due there, for a day that moves it by a few minutes."""
        at = lambda t: int(t[:2]) * 60 + int(t[3:])  # noqa: E731
        rows = self.con.execute(
            "SELECT hm FROM history WHERE crs = ? AND toc = ? AND headcode = ?",
            (crs, toc, headcode),
        )
        near = sorted((abs(at(t) - at(hm)), t) for (t,) in rows)
        return near[0][1] if near and near[0][0] <= SAME_TRAIN_MIN else None


def summary(past: list[tuple], kind: str, strip: bool = False) -> dict | None:
    """What the days say, in counts. None when there are too few to say anything."""
    if len(past) < MIN_DAYS:
        return None
    ran = sorted(late for _, late, _ in past if late != GONE)
    gone = [why for _, late, why in past if late == GONE]
    slow = [why for _, late, why in past if late != GONE and late >= ON_TIME_MIN]
    out = {
        "days": len(past), "day_kind": kind, "first_day": past[0][0], "last_day": past[-1][0],
        "on_time": sum(x < ON_TIME_MIN for x in ran), "late": len(slow),
        "very_late": sum(x >= VERY_LATE_MIN for x in ran), "cancelled": len(gone),
        "cancelled_for_crew": sum(is_crew(w) for w in gone),
        "usual_late_min": max(0, ran[len(ran) // 2]) if ran else None,
    }  # fmt: skip
    if strip:
        out["strip"] = [
            {"day": d, "late_min": None if late == GONE else late, "cancelled": late == GONE,
             "why": words(why) if late == GONE or late >= ON_TIME_MIN else None}
            for d, late, why in past[-STRIP:]
        ]  # fmt: skip
        out["reasons"] = top_reasons([*gone, *slow])
    return out


def top_reasons(codes: list[int], most: int = 3) -> list[dict]:
    """The commonest reasons that we can name."""
    known = Counter(words(c) for c in codes if c in reasons()["reasons"])
    return [{"text": t, "n": n} for t, n in known.most_common(most)]

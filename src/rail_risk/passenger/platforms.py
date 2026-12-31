# ruff: noqa: E501, S608  (table names and paths are ours; request values are always bound parameters)
"""The platform a train usually uses, for when none has been given yet.

A train is the same one from day to day when it has the same operator, headcode and planned time at
the stop, as in rail_risk.passenger.history. For each platform it has used there we keep the days,
as one bit a day, and a look-up only counts days before the day asked about.

Measured on 580,000 stops from October to December, using earlier days only, the share of past days
on a platform is close to the chance of it being used again (reports/passenger/platforms.json).
"""

import sqlite3
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path

import duckdb

from rail_risk.ingest.pport_extract import train_pool_view
from rail_risk.passenger.clock import LONDON

PLATFORMS = Path("data/interim/passenger/platforms.sqlite")
BACK_DAYS = 45  # older days can belong to another timetable
MIN_DAYS = 5
SURE = 0.7  # it has to have used the platform on this share of them


def day_platforms(root: Path, day: date, dest: Path, only: set[str] | None = None) -> None:
    """The platform each train ended up with at each stop of one day. `only` as in history.day_stops."""
    con = duckdb.connect()
    con.execute("SET TimeZone='UTC'; SET memory_limit='2GB'; SET threads=2")
    for v, t, cols in (
        ("s", "schedules", ["rid", "toc", "train_id", "is_passenger", "train_cat"]),
        ("u", "stop_updates", ["rid", "tpl", "pt_arr", "pt_dep", "plat", "message_time"]),
    ):
        if not train_pool_view(con, root, v, t, cols, [day]):
            raise ValueError(f"no {t} for {day}")
    con.execute("CREATE TEMP TABLE chosen (rid TEXT)")
    if only is not None:
        con.execute("INSERT INTO chosen SELECT unnest(?)", [sorted(only)])
    some = "" if only is None else "AND rid IN (SELECT rid FROM chosen)"
    con.execute(f"""COPY (
        WITH f AS (SELECT rid, any_value(toc) AS toc, any_value(train_id) AS headcode FROM s
                   WHERE is_passenger AND coalesce(train_cat, '') NOT IN ('BR', 'BS', 'SS') {some} GROUP BY rid),
        x AS (SELECT rid, tpl, coalesce(pt_dep, pt_arr) AS plan, plat, message_time FROM u
              WHERE plat IS NOT NULL AND coalesce(pt_dep, pt_arr) IS NOT NULL)
        SELECT tpl, strftime(timezone('Europe/London', plan), '%H:%M') AS hm, toc, headcode, DATE '{day}' AS day,
               arg_max(plat, message_time) AS plat
        FROM x JOIN f USING (rid) WHERE headcode IS NOT NULL GROUP BY rid, tpl, plan, toc, headcode
    ) TO '{dest}' (FORMAT parquet)""")
    con.close()


def _tables(con: sqlite3.Connection) -> None:
    con.execute("CREATE TABLE days (i INTEGER PRIMARY KEY, day TEXT UNIQUE)")
    con.execute(
        "CREATE TABLE used (tpl TEXT, hm TEXT, toc TEXT, headcode TEXT, plat TEXT, days BLOB, "
        "PRIMARY KEY (tpl, hm, toc, headcode, plat)) WITHOUT ROWID"
    )


def pack(files: list[Path], dest: Path) -> dict:
    """The site's file, from one Parquet file a day."""
    days = sorted(date.fromisoformat(f.stem) for f in files)
    tmp = dest.with_suffix(".building")
    tmp.unlink(missing_ok=True)
    out = sqlite3.connect(tmp)
    _tables(out)
    out.executemany("INSERT INTO days VALUES (?,?)", [(i, str(d)) for i, d in enumerate(days)])
    con = duckdb.connect()
    con.execute("SET memory_limit='2GB'; SET threads=4; SET preserve_insertion_order=false")
    names = ", ".join(f"'{f}'" for f in files)
    at = {d: i for i, d in enumerate(days)}
    # a stop seen on a handful of days in all can never pass MIN_DAYS
    cur = con.execute(f"""
        SELECT tpl, hm, toc, headcode, plat, list(DISTINCT day) FROM read_parquet([{names}])
        SEMI JOIN (SELECT tpl, hm, toc, headcode FROM read_parquet([{names}]) GROUP BY ALL HAVING count(DISTINCT day) >= {MIN_DAYS})
        USING (tpl, hm, toc, headcode) GROUP BY tpl, hm, toc, headcode, plat""")
    n = 0
    while rows := cur.fetchmany(20_000):
        out.executemany("INSERT INTO used VALUES (?,?,?,?,?,?)", [(*r[:5], _blob(sum(1 << at[d] for d in r[5]))) for r in rows])  # fmt: skip
        n += len(rows)
    out.commit()
    out.close()
    con.close()
    tmp.replace(dest)
    return {"platforms": n, "days": len(days)}


def _blob(bits: int) -> bytes:
    return bits.to_bytes((bits.bit_length() + 7) // 8, "little")


def add_day(board: Path, day: date, dest: Path) -> int:
    """Put a day that has ended in the file the site reads, from the live board."""
    src = sqlite3.connect(f"file:{board}?mode=ro", uri=True)
    ours = (f"{day:%Y%m%d}", f"{day:%Y%m%d}~")
    # in SQLite the other columns of a max() come from the row that holds it
    rows = src.execute(
        "SELECT e.tpl, coalesce(e.dep, e.arr), t.toc, t.headcode, e.plat, max(e.t) FROM events e "
        "JOIN (SELECT rid, toc, headcode, max(seen) FROM trains WHERE rid BETWEEN ? AND ? GROUP BY rid) t USING (rid) "
        "WHERE e.rid BETWEEN ? AND ? AND e.plat IS NOT NULL AND t.headcode IS NOT NULL "
        "AND coalesce(e.dep, e.arr) IS NOT NULL GROUP BY e.rid, e.tpl, coalesce(e.dep, e.arr)",
        (*ours, *ours),
    ).fetchall()
    src.close()
    con = sqlite3.connect(dest, timeout=30)
    with con:
        if con.execute("SELECT 1 FROM days WHERE day = ?", (str(day),)).fetchone():
            return 0
        i = con.execute("SELECT coalesce(max(i), -1) + 1 FROM days").fetchone()[0]
        con.execute("INSERT INTO days VALUES (?,?)", (i, str(day)))
        for tpl, plan, toc, hc, plat, _ in rows:
            key = (tpl, datetime.fromtimestamp(plan, LONDON).strftime("%H:%M"), toc, hc, plat)
            old = con.execute("SELECT days FROM used WHERE tpl = ? AND hm = ? AND toc = ? AND headcode = ? AND plat = ?", key).fetchone()  # fmt: skip
            bits = (int.from_bytes(old[0], "little") if old else 0) | 1 << i
            con.execute("INSERT OR REPLACE INTO used VALUES (?,?,?,?,?,?)", (*key, _blob(bits)))
    con.close()
    return len(rows)


def pick(seen: dict[str, int], least: int = MIN_DAYS, sure: float = SURE) -> dict | None:
    """The platform used most, when it was used often enough to be worth saying."""
    days = sum(seen.values())
    if days < least:
        return None
    plat, n = max(seen.items(), key=lambda x: x[1])
    return {"platform": plat, "used": n, "days": days} if n / days >= sure else None


class Platforms:
    def __init__(self, path: Path = PLATFORMS):
        self.con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, check_same_thread=False)
        self.masks: dict[str, int] = {}

    def _before(self, on: str) -> int:
        """The days that count for a train of `on`, as bits."""
        if on not in self.masks:
            lo = str(date.fromordinal(date.fromisoformat(on).toordinal() - BACK_DAYS))
            rows = self.con.execute("SELECT i FROM days WHERE day >= ? AND day < ?", (lo, on))
            self.masks[on] = sum(1 << i for (i,) in rows)
        return self.masks[on]

    def of_train(self, toc: str, headcode: str, stops: list[tuple[str, str]], on: str) -> list[dict | None]:  # fmt: skip
        """For each (place, planned local time) of a train."""
        mask = self._before(on)
        out: list[dict | None] = []
        for tpl, hm in stops:
            seen: dict[str, int] = defaultdict(int)
            for plat, days in self.con.execute("SELECT plat, days FROM used WHERE tpl = ? AND hm = ? AND toc = ? AND headcode = ?", (tpl, hm, toc, headcode)):  # fmt: skip
                if n := (int.from_bytes(days, "little") & mask).bit_count():
                    seen[plat] += n
            out.append(pick(seen))
        return out

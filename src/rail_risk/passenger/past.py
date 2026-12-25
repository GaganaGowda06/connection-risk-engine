# ruff: noqa: E501, S608  (table names and paths are ours; request values are always bound parameters)
"""What past days say: how far arrivals land from what was expected, and how often a change worked.

`spread` holds the quantiles of actual arrival minus expected arrival at any station, by minutes to
go, by how late the train is expected, by how long its journey is and for its last stop apart. It turns the feed's single time into a range.
`runs` holds what happened to each train at the change stations, day by day, so a planned change
can be looked up by its timetable before anybody can forecast it.
Both are read through the split guard, so locked days never reach them.
"""

import json
import os
import sqlite3
from datetime import date
from pathlib import Path

import duckdb
import numpy as np

from rail_risk.ingest.pport_extract import train_pool_view

SPREAD = Path("reports/passenger/spread.json")
LEVELS = (0.02, 0.1, 0.25, 0.5, 0.75, 0.9, 0.98)
LEADS = (0, 10, 20, 40, 80, 150)  # minutes to the expected arrival, lower edges
LATES = (-999, 2, 8, 20)  # minutes late as expected now, lower edges
RUNS = (0, 45, 120)  # minutes from the train's own start to this stop, lower edges
MAX_LEAD = 240
STEP_S = 1200  # the clock times at which each day is looked at
MIN_DAYS = 10


def errors(root: Path, day: date, stations: Path, sample: int = 8) -> duckdb.DuckDBPyRelation:
    """(lead, late, run, err) in minutes, and whether it is the last stop: every 20 minutes of the day, for one stop in `sample`, what the
    feed expected for an arrival still to come and how far from it the train then arrived."""
    con = duckdb.connect()
    con.execute("SET TimeZone='UTC'; SET memory_limit='3GB'; SET threads=3")
    train_pool_view(con, root, "u", "stop_updates", ["rid", "tpl", "event", "pt_arr", "pt_dep", "est", "actual", "message_time"], [day])  # fmt: skip
    train_pool_view(con, root, "s", "schedules", ["rid", "is_passenger", "train_cat"], [day])
    con.execute(f"""CREATE TEMP TABLE a AS
        SELECT rid, tpl, epoch(pt_arr)::BIGINT AS plan, pt_dep IS NULL AS last, epoch(message_time) AS t,
               epoch(est) AS est, epoch(actual) AS act
        FROM u SEMI JOIN (SELECT rid FROM s WHERE is_passenger AND coalesce(train_cat, '') NOT IN ('BR', 'BS', 'SS')) USING (rid)
        WHERE event = 'arr' AND pt_arr IS NOT NULL AND tpl IN (SELECT tiploc FROM '{stations}' WHERE crs IS NOT NULL)
          AND hash(rid, tpl) % {sample} = 0""")
    con.execute(
        "CREATE TEMP TABLE starts AS SELECT rid, epoch(min(pt_dep)) AS start FROM u GROUP BY rid"
    )
    con.execute("""CREATE TEMP TABLE done AS
        SELECT rid, tpl, plan, any_value(last) AS last, arg_max(act, t) AS act, min(t) AS told FROM a
        WHERE act IS NOT NULL AND abs(act - plan) <= 43200 GROUP BY rid, tpl, plan""")
    con.execute(f"""CREATE TEMP TABLE asked AS
        SELECT *, unnest(generate_series(((plan - {MAX_LEAD} * 60) // {STEP_S}) * {STEP_S}, act::BIGINT, {STEP_S})) AS now
        FROM done""")
    con.execute(
        "CREATE TEMP TABLE ests AS SELECT rid, tpl, plan, t, est FROM a WHERE est IS NOT NULL AND abs(est - plan) <= 43200"
    )
    con.execute("""CREATE TEMP TABLE seen AS
        SELECT q.*, coalesce(e.est, q.plan) AS best FROM asked q ASOF LEFT JOIN ests e
        ON q.rid = e.rid AND q.tpl = e.tpl AND q.plan = e.plan AND q.now >= e.t WHERE q.told > q.now""")
    return con.sql(f"""
        SELECT greatest(best - now, 0) / 60 AS lead, (best - plan) / 60 AS late, (plan - start) / 60 AS run,
               last::INT AS last, (act - best) / 60 AS err
        FROM seen JOIN starts USING (rid)
        WHERE best - now <= {MAX_LEAD} * 60 AND best >= now AND start IS NOT NULL""")


def _bin(edges: tuple, x) -> np.ndarray:
    return np.clip(np.searchsorted(edges, x, side="right") - 1, 0, len(edges) - 1)


KEYS = ("lead", "late", "run", "last")


def cell(lead, late, run, last) -> tuple:
    return _bin(LEADS, lead), _bin(LATES, late), _bin(RUNS, run), np.asarray(last).astype(int)


def fit_spread(parts: list) -> list[dict]:
    """A group with few arrivals takes the range of all trains as far away and as late."""
    got = {k: np.concatenate([p[k] for p in parts]) for k in (*KEYS, "err")}
    shape = (len(LEADS), len(LATES), len(RUNS), 2)
    where = cell(*(got[k] for k in KEYS))
    at, wide, out = np.ravel_multi_index(where, shape), where[0] * len(LATES) + where[1], []
    for i in range(int(np.prod(shape))):
        a, b, c, d = np.unravel_index(i, shape)
        e = got["err"][at == i]
        name = {"lead": LEADS[a], "late": LATES[b], "run": RUNS[c], "last": int(d)}
        n = len(e)
        if n < 500:
            e = got["err"][wide == a * len(LATES) + b]
        if len(e) < 500:
            raise ValueError(f"only {len(e)} arrivals for {name}")
        out.append({**name, "n": n, "q": [round(float(v), 2) for v in np.quantile(e, LEVELS)]})  # fmt: skip
    return out


class Spread:
    def __init__(self, path: Path = SPREAD):
        cells = json.loads(path.read_text())["cells"]
        self.q = np.array([c["q"] for c in cells]).reshape(len(LEADS), len(LATES), len(RUNS), 2, len(LEVELS))  # fmt: skip

    def quantiles(self, best: float, plan: float, start: float, last: bool, now: float):
        """When the train will arrive (epoch seconds) at each of LEVELS. Never in the past."""
        at = cell((best - now) / 60, (best - plan) / 60, (plan - start) / 60, last)
        return np.maximum(best + 60 * self.q[at], now)


# ---------------------------------------------------------------- past changes


def day_runs(root: Path, day: date, tpls: list[str], only: set[str] | None = None) -> list[tuple]:
    """One row per train, side and day at each of the places. `only` as in history.day_stops."""
    con = duckdb.connect()
    con.execute("SET TimeZone='UTC'; SET memory_limit='2GB'; SET threads=2")
    for v, t, cols in (
        ("s", "schedules", ["rid", "toc", "train_id", "is_passenger", "train_cat"]),
        ("p", "schedule_points", ["rid", "tpl", "pt_arr", "pt_dep", "cancelled", "message_time"]),
        ("a", "stop_actuals", ["rid", "tpl", "event", "pt_arr", "pt_dep", "actual"]),
    ):
        if v == "a" and not (root / t / f"service_date={day}").exists():
            t = "stop_updates"
        if not train_pool_view(con, root, v, t, cols, [day]):
            raise ValueError(f"no {t} for {day}")
    at = ", ".join(f"'{t}'" for t in tpls)
    side = "CASE {0} WHEN 'arr' THEN epoch(pt_arr) ELSE epoch(pt_dep) END::BIGINT"
    con.execute("""CREATE TEMP TABLE f AS SELECT rid, any_value(toc) AS toc, any_value(train_id) AS hc FROM s
        WHERE is_passenger AND coalesce(train_cat, '') NOT IN ('BR', 'BS', 'SS') GROUP BY rid""")
    con.execute(f"""CREATE TEMP TABLE c AS SELECT rid, tpl, side, {side.format("side")} AS plan,
        arg_max(cancelled, message_time) AS gone FROM p, (VALUES ('arr'), ('dep')) v(side)
        WHERE tpl IN ({at}) GROUP BY rid, tpl, side, plan HAVING plan IS NOT NULL""")
    con.execute(f"""CREATE TEMP TABLE d AS SELECT rid, tpl, event AS side, {side.format("event")} AS plan,
        max(epoch(actual))::BIGINT AS act FROM a WHERE tpl IN ({at}) AND event IN ('arr', 'dep') GROUP BY ALL""")
    rows = con.execute(f"""
        SELECT rid, tpl, side, strftime(timezone('Europe/London', to_timestamp(plan)), '%H:%M'), toc, hc, '{day}',
               plan, CASE WHEN abs(act - plan) <= 43200 THEN act END, coalesce(gone, false)::INT
        FROM c JOIN f USING (rid) LEFT JOIN d USING (rid, tpl, side, plan)""").fetchall()
    con.close()
    return [r[1:] for r in rows if only is None or r[0] in only]


def write_runs(rows: list[tuple], dest: Path) -> int:
    tmp = dest.with_suffix(".building")
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp.unlink(missing_ok=True)
    out = sqlite3.connect(tmp)
    out.execute(
        "CREATE TABLE runs (tpl TEXT, side TEXT, hm TEXT, toc TEXT, headcode TEXT, day TEXT, "
        "plan INT, actual INT, gone INT)"
    )
    out.executemany("INSERT INTO runs VALUES (?,?,?,?,?,?,?,?,?)", rows)
    out.execute("CREATE INDEX ix_runs ON runs (tpl, side, hm, toc, headcode, day)")
    out.commit()
    out.close()
    os.replace(tmp, dest)
    return len(rows)


def add_runs(rows: list[tuple], dest: Path, most_days: int) -> int:
    """Put one more day in the file the site is reading, and let the oldest go."""
    con = sqlite3.connect(dest, timeout=30)
    with con:
        con.execute("DELETE FROM runs WHERE day = ?", (rows[0][5],))
        con.executemany("INSERT INTO runs VALUES (?,?,?,?,?,?,?,?,?)", rows)
        days = [r[0] for r in con.execute("SELECT DISTINCT day FROM runs ORDER BY day DESC")]
        if len(days) > most_days:
            con.execute("DELETE FROM runs WHERE day <= ?", (days[most_days],))
    con.close()
    return min(len(days), most_days)


def day_kind(day: str) -> str:
    w = date.fromisoformat(day).weekday()
    return "weekday" if w < 5 else ("Saturday" if w == 5 else "Sunday")


def past_change(
    con: sqlite3.Connection, tpl: str, first: tuple, second: tuple, need: float, day: str
) -> dict | None:
    """How the same two trains met on earlier days of the same kind. `first` and `second` are
    (planned local time, operator, headcode). None when too few days are known."""
    sql = "SELECT day, plan, actual, gone FROM runs WHERE tpl = ? AND side = ? AND hm = ? AND toc = ? AND headcode = ? AND day < ?"
    a = {r[0]: r for r in con.execute(sql, (tpl, "arr", *first, day))}
    z = {r[0]: r for r in con.execute(sql, (tpl, "dep", *second, day))}
    made = missed = off = 0
    used = []
    for d in sorted(a.keys() & z.keys()):
        if day_kind(d) != day_kind(day):
            continue
        (_, _, arr, x), (_, _, dep, y) = a[d], z[d]
        if x or y:
            off += 1
        elif arr is None or dep is None:
            continue  # nobody reported it, so it is not known
        elif arr + need * 60 <= dep:
            made += 1
        else:
            missed += 1
        used.append(d)
    if len(used) < MIN_DAYS:
        return None
    return {"days": len(used), "made": made, "missed": missed, "cancelled": off,
            "day_kind": day_kind(day), "first_day": used[0], "last_day": used[-1]}  # fmt: skip

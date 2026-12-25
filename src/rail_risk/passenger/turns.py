# ruff: noqa: E501, S608  (table names and paths are ours; request values are always bound parameters)
"""A train's previous trip, and what it says about this one before the boards do.

Darwin links most trains to the trip the same vehicle makes before it. When that trip is so late
that the vehicle can't be back and turned round in time, this train will probably leave late, even
while its own entry still says on time. `looks` measures that on past days, `fit` turns it into
chances and `Turns` reads them. Past days are read through the split guard.
"""

import json
from datetime import date
from pathlib import Path

import duckdb
import numpy as np

from rail_risk.ingest.pport_extract import train_pool_view
from rail_risk.passenger.past import LEVELS, _bin

TURNS = Path("reports/passenger/turns.json")
TURN_MIN = 4  # a vehicle can be turned round in this many minutes when it is late
LEADS = (0, 20, 45, 75)  # minutes to the planned departure, lower edges
SHORTS = (-999, 1, 3, 5, 10)  # minutes the vehicle will be late for this trip, lower edges
MAX_LEAD = 120
QUIET_MIN = 5  # the feed itself says nothing while it expects less delay than this
ASK_AT = (15, 30, 45, 60, 90, 120)
MIN_CELL = 100
EVEN = np.linspace(0.025, 0.975, 20)


def looks(root: Path, day: date) -> duckdb.DuckDBPyRelation:
    """One row per linked train and time asked: lead, the minutes the vehicle will be late for the
    trip (short), what the feed expects (told), how late it left (left; null when it was cancelled
    after we asked) and whether the previous trip was cancelled by then (gone)."""
    con = duckdb.connect()
    con.execute("SET TimeZone='UTC'; SET memory_limit='3GB'; SET threads=3")
    for v, t, cols in (
        ("j", "associations", ["main_rid", "assoc_rid", "category", "tiploc", "is_cancelled", "is_deleted", "message_time"]),
        ("s", "schedules", ["rid", "is_passenger", "is_active", "train_cat"]),
        ("p", "schedule_points", ["rid", "tpl", "pt_arr", "pt_dep", "cancelled", "message_time"]),
        ("u", "stop_updates", ["rid", "tpl", "event", "pt_arr", "pt_dep", "est", "actual", "message_time"]),
    ):  # fmt: skip
        if not train_pool_view(con, root, v, t, cols, [day]):
            raise ValueError(f"no {t} for {day}")
    con.execute("""CREATE TEMP TABLE keep AS SELECT DISTINCT rid FROM s
        WHERE is_passenger AND is_active AND coalesce(train_cat, '') NOT IN ('BR', 'BS', 'SS')""")
    con.execute("""CREATE TEMP TABLE l AS SELECT main_rid AS a, assoc_rid AS z, tiploc AS tpl, message_time AS t,
          coalesce(is_cancelled, false) OR coalesce(is_deleted, false) AS off
        FROM j WHERE category = 'NP' AND main_rid IN (FROM keep) AND assoc_rid IN (FROM keep)""")
    con.execute("""CREATE TEMP TABLE pt AS SELECT rid, tpl, pt_arr, pt_dep, min(message_time) FILTER (cancelled) AS gone_at,
          arg_max(cancelled, message_time) AS gone FROM p WHERE rid IN (SELECT a FROM l UNION SELECT z FROM l)
          AND (pt_arr IS NOT NULL OR pt_dep IS NOT NULL) GROUP BY ALL""")
    con.execute("""CREATE TEMP TABLE e AS SELECT rid, tpl, event, pt_arr, pt_dep, message_time AS t, est, actual FROM u
        WHERE rid IN (SELECT a FROM l UNION SELECT z FROM l) AND event IN ('arr', 'dep') AND (est IS NOT NULL OR actual IS NOT NULL)""")
    con.execute("""CREATE TEMP TABLE done AS SELECT rid, tpl, event, pt_arr, pt_dep, arg_max(actual, t) AS act FROM e
        WHERE actual IS NOT NULL GROUP BY ALL""")
    con.execute(f"""CREATE TEMP TABLE asked AS SELECT rid AS z, tpl, pt_dep AS dep, gone_at AS z_gone, gone AS z_off, lead,
          pt_dep - lead * INTERVAL 1 MINUTE AS now
        FROM pt, (SELECT unnest({list(ASK_AT)}) AS lead) WHERE pt_dep IS NOT NULL AND pt_arr IS NULL AND rid IN (SELECT z FROM l)""")
    con.execute("""CREATE TEMP TABLE q AS SELECT k.*, l.a, pa.pt_arr AS arr, pa.gone_at AS a_gone
        FROM asked k ASOF JOIN l ON l.z = k.z AND l.tpl = k.tpl AND k.now >= l.t
        JOIN pt pa ON pa.rid = l.a AND pa.tpl = k.tpl AND pa.pt_arr IS NOT NULL
        WHERE NOT l.off AND k.dep >= pa.pt_arr""")
    return con.sql(f"""
        WITH w AS (
          SELECT q.*, coalesce(ea.actual, ea.est) AS prev, ez.est AS mine, d.act
          FROM q
          ASOF LEFT JOIN (FROM e WHERE event = 'arr') ea ON ea.rid = q.a AND ea.tpl = q.tpl AND ea.pt_arr = q.arr AND q.now >= ea.t
          ASOF LEFT JOIN (FROM e WHERE event = 'dep') ez ON ez.rid = q.z AND ez.tpl = q.tpl AND ez.pt_dep = q.dep AND q.now >= ez.t
          LEFT JOIN (FROM done WHERE event = 'dep') d ON d.rid = q.z AND d.tpl = q.tpl AND d.pt_dep = q.dep)
        SELECT lead, z, epoch(dep - arr) / 60 AS turn,
               epoch(coalesce(prev, arr) - dep) / 60 + least({TURN_MIN}, epoch(dep - arr) / 60) AS short,
               epoch(coalesce(mine, dep) - dep) / 60 AS told, epoch(act - dep) / 60 AS left_late,
               (z_off AND z_gone > now)::INT AS cancelled, coalesce(a_gone <= now, false)::INT AS gone
        FROM w WHERE (z_gone IS NULL OR z_gone > now)
          AND (act IS NOT NULL OR z_off) AND (act IS NULL OR act >= now)""")


def fit(rows: dict) -> list[dict]:
    """What happened next for trains the feed still called on time, by lead and by how late the
    vehicle would be. The first group is the trains with nothing wrong, to compare with."""
    ok = (rows["told"] < QUIET_MIN) & (rows["gone"] == 0)
    lead, short = _bin(LEADS, rows["lead"]), _bin(SHORTS, rows["short"])
    left, off = np.asarray(rows["left_late"], dtype=float), np.asarray(rows["cancelled"]) == 1
    out = []
    for i, a in enumerate(LEADS):
        for j, b in enumerate(SHORTS):
            at = ok & (lead == i) & (short == j)
            ran = left[at & ~off]
            if len(ran) < MIN_CELL:
                raise ValueError(f"only {len(ran)} trains for {a} minutes out, {b} short")
            out.append({"lead": a, "short": b, "n": int(at.sum()), "late_5": round(float((ran >= 5).sum() / at.sum()), 4),
                        "cancelled": round(float(off[at].mean()), 4), "q": [round(float(v), 1) for v in np.quantile(ran, LEVELS)]})  # fmt: skip
    return out


class Turns:
    def __init__(self, path: Path = TURNS):
        self.cells = {(c["lead"], c["short"]): c for c in json.loads(path.read_text())["cells"]}

    def read(self, lead: float, short: float) -> dict | None:
        """The group a train is in, or None when its vehicle should be back in time."""
        if not 0 <= lead <= MAX_LEAD or short < SHORTS[1]:
            return None
        return self.cells[LEADS[_bin(LEADS, lead)], SHORTS[_bin(SHORTS, short)]]

    def usual(self, lead: float) -> dict:
        return self.cells[LEADS[_bin(LEADS, lead)], SHORTS[0]]


def short_by(back: int, dep: int, plan: int) -> float:
    """Minutes the vehicle will be late for a trip leaving at `dep`, when it was planned back at
    `plan` and is now expected at `back` (epoch seconds)."""
    return (back - dep) / 60 + min(TURN_MIN, (dep - plan) / 60)


def carry(q_left: list[float], arrivals: np.ndarray, now: float) -> np.ndarray:
    """Arrival times (epoch seconds at LEVELS) for a train expected on time at `arrivals`, once
    its likely late start, in minutes at LEVELS, is added."""
    a = np.interp(EVEN, LEVELS, arrivals)
    late = np.maximum(np.interp(EVEN, LEVELS, q_left), 0) * 60
    return np.maximum(np.quantile(np.add.outer(a, late).ravel(), LEVELS), now)

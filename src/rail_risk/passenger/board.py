# ruff: noqa: E501, S608  (table names and paths are ours; request values are always bound parameters)
"""The train board: every passenger train and stop of the replayed days, as known at any minute.

Built once from the parsed Darwin tables. Schedules keep every version and stop updates keep every
change, each with the time its message arrived, so a query at `now` sees only what was known then:
an amended timetable, a new platform or an actual time never shows before its message.
Times are epoch seconds (UTC).
"""

import json
import os
import sqlite3
from datetime import date
from pathlib import Path

import duckdb

from rail_risk.ingest.pport_extract import train_pool_view

STATION_REF = Path("data/interim/ref/tiploc_crs.parquet")
TABLES = {
    "trains": "rid TEXT, seen INT, toc TEXT, headcode TEXT, deleted INT, cancel_reason INT",
    "calls": "rid TEXT, seen INT, seq INT, crs TEXT, tpl TEXT, arr INT, dep INT, cancelled INT",
    "events": (
        "rid TEXT, tpl TEXT, arr INT, dep INT, event TEXT, t INT, est INT, actual INT, "
        "delayed INT, plat TEXT, removed INT"
    ),
    "stations": "crs TEXT PRIMARY KEY, name TEXT",
    "minutes": "m INTEGER PRIMARY KEY",
    "meta": "k TEXT PRIMARY KEY, v TEXT",
}
INDEXES = (
    "CREATE INDEX ix_calls_dep ON calls (crs, dep)",
    "CREATE INDEX ix_calls_arr ON calls (crs, arr)",
    "CREATE INDEX ix_calls_rid ON calls (rid, seen)",
    "CREATE INDEX ix_trains_rid ON trains (rid, seen)",
    "CREATE INDEX ix_events_rid ON events (rid, t)",
)
SCHEDULE_COLS = [
    "rid", "toc", "train_id", "train_cat", "is_passenger", "is_active", "deleted",
    "cancel_reason", "message_time",
]  # fmt: skip
POINT_COLS = ["rid", "seq", "tpl", "pt_arr", "pt_dep", "cancelled", "message_time"]
UPDATE_COLS = [
    "rid", "tpl", "event", "pt_arr", "pt_dep", "est", "actual", "delayed", "plat",
    "plat_suppressed", "suppressed", "actual_removed", "message_time",
]  # fmt: skip
NOT_TRAINS = "('BR', 'BS', 'SS')"  # replacement buses and ships


def _copy(con: duckdb.DuckDBPyConnection, out: sqlite3.Connection, table: str, sql: str) -> int:
    cur, n = con.execute(sql), 0
    while rows := cur.fetchmany(50_000):
        out.executemany(f"INSERT INTO {table} VALUES ({','.join('?' * len(rows[0]))})", rows)
        n += len(rows)
    return n


def build(
    root: Path, days: list[date], dest: Path, station_ref: Path = STATION_REF, memory_gb: int = 3
) -> dict[str, int]:
    """Write the board for `days`. Reads through the split guard, so closed days are refused."""
    con = duckdb.connect()
    con.execute(f"SET TimeZone='UTC'; SET memory_limit='{memory_gb}GB'; SET threads=4")
    for view, table, cols in (
        ("s", "schedules", SCHEDULE_COLS),
        ("p", "schedule_points", POINT_COLS),
        ("u", "stop_updates", UPDATE_COLS),
    ):
        found = train_pool_view(con, root, view, table, cols, days)
        if not found or con.execute(f"SELECT count(*) FROM {view}").fetchone()[0] == 0:
            raise ValueError(f"no readable {table} rows for {days[0]} to {days[-1]}")
    con.execute(
        "CREATE TEMP TABLE st AS SELECT tiploc AS tpl, any_value(crs) AS crs, "
        f"any_value(coalesce(station_name, naptan_name)) AS name FROM '{station_ref}' "
        "WHERE crs IS NOT NULL GROUP BY tiploc"
    )
    con.execute(
        "CREATE TEMP TABLE keep AS SELECT DISTINCT rid FROM s "
        f"WHERE is_passenger AND is_active AND coalesce(train_cat, '') NOT IN {NOT_TRAINS}"
    )
    tmp = dest.with_suffix(".building")
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp.unlink(missing_ok=True)
    out = sqlite3.connect(tmp)
    try:
        out.execute("PRAGMA journal_mode=OFF")
        out.execute("PRAGMA synchronous=OFF")
        for name, cols in TABLES.items():
            out.execute(f"CREATE TABLE {name} ({cols})")
        n = {
            "trains": _copy(con, out, "trains", """
                SELECT rid, ceil(epoch(message_time))::BIGINT, toc, train_id, deleted::INT, cancel_reason
                FROM s SEMI JOIN keep USING (rid)"""),
            "calls": _copy(con, out, "calls", """
                SELECT p.rid, ceil(epoch(p.message_time))::BIGINT, p.seq, st.crs, p.tpl,
                       epoch(p.pt_arr)::BIGINT, epoch(p.pt_dep)::BIGINT, p.cancelled::INT
                FROM p SEMI JOIN keep USING (rid) LEFT JOIN st ON st.tpl = p.tpl
                WHERE p.pt_arr IS NOT NULL OR p.pt_dep IS NOT NULL"""),
            "events": _copy(con, out, "events", """
                WITH e AS (
                  SELECT rid, tpl, epoch(pt_arr)::BIGINT AS arr, epoch(pt_dep)::BIGINT AS dep, event,
                         ceil(epoch(message_time))::BIGINT AS t, epoch(est)::BIGINT AS est,
                         epoch(actual)::BIGINT AS actual, coalesce(delayed, false)::INT AS delayed,
                         CASE WHEN coalesce(plat_suppressed, false) OR coalesce(suppressed, false)
                              THEN NULL ELSE plat END AS plat,
                         coalesce(actual_removed, false)::INT AS removed, message_time
                  FROM u SEMI JOIN keep USING (rid)
                  WHERE event IN ('arr', 'dep') AND (pt_arr IS NOT NULL OR pt_dep IS NOT NULL)),
                c AS (
                  SELECT *, hash(est, actual, delayed, plat, removed) AS now_h,
                         lag(hash(est, actual, delayed, plat, removed)) OVER (
                           PARTITION BY rid, tpl, arr, dep, event ORDER BY message_time) AS was_h
                  FROM e)
                SELECT rid, tpl, arr, dep, event, t, est, actual, delayed, plat, removed
                FROM c WHERE was_h IS DISTINCT FROM now_h ORDER BY message_time"""),
            "stations": _copy(con, out, "stations", """
                SELECT crs, any_value(name) FROM st WHERE name IS NOT NULL
                  AND tpl IN (SELECT DISTINCT tpl FROM p WHERE pt_arr IS NOT NULL OR pt_dep IS NOT NULL)
                GROUP BY crs"""),
            "minutes": _copy(con, out, "minutes", """
                SELECT DISTINCT ceil(epoch(message_time) / 60)::BIGINT FROM u"""),
        }  # fmt: skip
        meta = {"days": [str(d) for d in days], "rows": n}
        out.execute("INSERT INTO meta VALUES ('board', ?)", (json.dumps(meta),))
        for sql in INDEXES:
            out.execute(sql)
        out.execute("ANALYZE")
        out.commit()
    except BaseException:
        out.close()
        tmp.unlink(missing_ok=True)
        raise
    out.close()
    con.close()
    os.replace(tmp, dest)
    return n


class Board:
    """Read-only queries, each bounded by `now`."""

    def __init__(self, path: Path):
        self.con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, check_same_thread=False)
        self.con.row_factory = sqlite3.Row

    def _all(self, sql: str, args: tuple = ()) -> list[dict]:
        return [dict(r) for r in self.con.execute(sql, args)]

    def stations(self, q: str, limit: int) -> list[dict]:
        """An exact code first, then names that start with the text, then names that contain it."""
        q = q.strip()
        esc = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        return self._all(
            "SELECT crs, name FROM stations WHERE crs = upper(?) OR name LIKE ? ESCAPE '\\' "
            "ORDER BY crs != upper(?), name NOT LIKE ? ESCAPE '\\', length(name), name LIMIT ?",
            (q, f"%{esc}%", q, f"{esc}%", limit),
        )

    def station_name(self, crs: str) -> str | None:
        r = self.con.execute("SELECT name FROM stations WHERE crs = ?", (crs,)).fetchone()
        return r[0] if r else None

    def last_message(self, now: int) -> int | None:
        r = self.con.execute("SELECT max(m) FROM minutes WHERE m <= ?", (now // 60,)).fetchone()
        return None if r[0] is None else r[0] * 60

    def train(self, rid: str, now: int) -> dict | None:
        """The newest schedule version known at `now`, with the newest event at every stop."""
        t = self._all(
            "SELECT * FROM trains WHERE rid = ? AND seen <= ? ORDER BY seen DESC LIMIT 1",
            (rid, now),
        )
        if not t or t[0]["deleted"]:
            return None
        calls = self._all(
            "SELECT c.*, s.name FROM calls c LEFT JOIN stations s ON s.crs = c.crs WHERE rid = ? "
            "AND seen = (SELECT max(seen) FROM calls WHERE rid = ? AND seen <= ?) ORDER BY seq",
            (rid, rid, now),
        )
        latest: dict[tuple, dict] = {}
        for e in self._all(
            "SELECT * FROM events WHERE rid = ? AND t <= ? ORDER BY t, rowid", (rid, now)
        ):
            latest[(e["tpl"], e["arr"], e["dep"], e["event"])] = e
        for c in calls:
            for ev in ("arr", "dep"):
                e = latest.get((c["tpl"], c["arr"], c["dep"], ev), {})
                c[f"{ev}_actual"] = None if e.get("removed") else e.get("actual")
                c[f"{ev}_est"] = e.get("est")
                c[f"{ev}_delayed"] = bool(e.get("delayed"))
                c[f"{ev}_plat"] = e.get("plat")
        return {**t[0], "calls": calls} if calls else None

    def candidates(self, crs: str, by: str, lo: int, hi: int, now: int) -> list[str]:
        """Trains planned at the station in the window in any version known at `now`."""
        col = "dep" if by == "dep" else "arr"
        rows = self.con.execute(
            f"SELECT DISTINCT rid, {col} FROM calls WHERE crs = ? AND {col} BETWEEN ? AND ? "
            f"AND seen <= ? ORDER BY {col}, rid",
            (crs, lo, hi, now),
        )
        return list(dict.fromkeys(r[0] for r in rows))

    def close(self) -> None:
        self.con.close()

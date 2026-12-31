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
from datetime import date, datetime
from pathlib import Path

import duckdb

from rail_risk.ingest.pport_extract import train_pool_view
from rail_risk.passenger.clock import LONDON

STATION_REF = Path("data/interim/ref/tiploc_crs.parquet")
TABLES = {
    # seen is exact: Darwin can send two versions of a train in the same second
    "trains": "rid TEXT, seen REAL, toc TEXT, headcode TEXT, deleted INT, cancel_reason INT",
    "calls": "rid TEXT, seen REAL, seq INT, crs TEXT, tpl TEXT, arr INT, dep INT, cancelled INT",
    # each planned stop once, from the first timetable version that had it: what searches read
    "visits": "rid TEXT, crs TEXT, arr INT, dep INT, seen REAL",
    # two trains that run as one from (JJ) or up to (VV) a place
    "joins": "a TEXT, z TEXT, kind TEXT, tpl TEXT, t REAL, off INT",
    # z is the next trip of the vehicle that runs a, from the same place
    "turns": "a TEXT, z TEXT, tpl TEXT, t REAL, off INT",
    "events": (
        "rid TEXT, tpl TEXT, arr INT, dep INT, event TEXT, t INT, est INT, actual INT, "
        "delayed INT, plat TEXT, removed INT"
    ),
    # why the train company says it is late, and how many coaches it has at a stop
    "whys": "rid TEXT, t REAL, reason INT",
    "coaches": "rid TEXT, tpl TEXT, t REAL, n INT",
    "stations": "crs TEXT PRIMARY KEY, name TEXT",
    # buses in place of trains: shown to passengers and never read by a model
    "buses": "rid TEXT, seen REAL, toc TEXT, deleted INT, seq INT, crs TEXT, arr INT, dep INT, cancelled INT",
    "minutes": "m INTEGER PRIMARY KEY",
    # what the change model reads, with exact message times (score.py)
    "firsts": "rid TEXT, tpl TEXT, arr INT, dep INT, seen REAL, toc TEXT, day INT",
    "reports": "rid TEXT, t REAL, actual REAL, tpl TEXT, event TEXT, late REAL",
    "arrivals": "tpl TEXT, day INT, t REAL, actual REAL, late REAL",
    "cancels": "tpl TEXT, day INT, t REAL",
    "meta": "k TEXT PRIMARY KEY, v TEXT",
}
INDEXES = (
    "CREATE INDEX ix_visits_dep ON visits (crs, dep, rid, seen)",
    "CREATE INDEX ix_visits_arr ON visits (crs, arr, rid, seen)",
    "CREATE INDEX ix_visits_rid ON visits (rid, crs)",
    "CREATE INDEX ix_joins ON joins (a, z)",
    "CREATE INDEX ix_turns ON turns (z, tpl, t)",
    "CREATE INDEX ix_whys ON whys (rid, t)",
    "CREATE INDEX ix_buses ON buses (crs, dep)",
    "CREATE INDEX ix_buses_rid ON buses (rid, seen)",
    "CREATE INDEX ix_coaches ON coaches (rid, t)",
    "CREATE INDEX ix_calls_rid ON calls (rid, seen)",
    "CREATE INDEX ix_trains_rid ON trains (rid, seen)",
    "CREATE INDEX ix_events_rid ON events (rid, t)",
    "CREATE INDEX ix_firsts_rid ON firsts (rid)",
    "CREATE INDEX ix_firsts_tpl ON firsts (tpl, day)",
    "CREATE INDEX ix_reports ON reports (rid, actual, t)",
    "CREATE INDEX ix_arrivals ON arrivals (tpl, day, actual)",
    "CREATE INDEX ix_cancels ON cancels (tpl, day, t)",
)
SCHEDULE_COLS = [
    "rid", "toc", "train_id", "train_cat", "is_passenger", "is_active", "deleted",
    "cancel_reason", "message_time",
]  # fmt: skip
POINT_COLS = ["rid", "seq", "tpl", "pt_arr", "pt_dep", "cancelled", "message_time"]
UPDATE_COLS = [
    "rid", "tpl", "event", "pt_arr", "pt_dep", "est", "actual", "delayed", "plat",
    "plat_suppressed", "suppressed", "actual_removed", "message_time", "wt_arr", "wt_dep",
    "wt_pass", "loc_late_reason", "ts_late_reason", "length",
]  # fmt: skip
LATE = """
  SELECT rid, tpl, event, epoch(message_time) AS t, epoch(actual) AS act,
         epoch(actual) - epoch(CASE event WHEN 'arr' THEN coalesce(pt_arr, wt_arr)
           WHEN 'dep' THEN coalesce(pt_dep, wt_dep) ELSE wt_pass END) AS late
  FROM u WHERE actual IS NOT NULL AND abs(late) <= 43200"""
NOT_TRAINS = "('BR', 'BS', 'SS')"  # replacement buses and ships


BUSES = """
  SELECT p.rid, epoch(p.message_time), s.toc, s.deleted::INT, p.seq, st.crs,
         epoch(p.pt_arr)::BIGINT, epoch(p.pt_dep)::BIGINT, p.cancelled::INT
  FROM p JOIN s ON s.rid = p.rid AND s.message_time = p.message_time JOIN st ON st.tpl = p.tpl
  WHERE s.is_passenger AND s.train_cat = 'BR' AND (p.pt_arr IS NOT NULL OR p.pt_dep IS NOT NULL)
  UNION ALL
  SELECT rid, epoch(message_time), toc, 1, -1, NULL, NULL, NULL, 0 FROM s
  WHERE deleted AND rid IN (SELECT rid FROM s WHERE is_passenger AND train_cat = 'BR')"""  # a taken-out bus may come without its stops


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
    joins = [
        "main_rid",
        "assoc_rid",
        "category",
        "tiploc",
        "is_cancelled",
        "is_deleted",
        "message_time",
    ]
    has_joins = train_pool_view(con, root, "j", "associations", joins, days)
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
                SELECT rid, epoch(message_time), toc, train_id, deleted::INT, cancel_reason
                FROM s SEMI JOIN keep USING (rid)"""),
            "calls": _copy(con, out, "calls", """
                SELECT p.rid, epoch(p.message_time), p.seq, st.crs, p.tpl,
                       epoch(p.pt_arr)::BIGINT, epoch(p.pt_dep)::BIGINT, p.cancelled::INT
                FROM p SEMI JOIN keep USING (rid) LEFT JOIN st ON st.tpl = p.tpl
                WHERE p.pt_arr IS NOT NULL OR p.pt_dep IS NOT NULL"""),
            "buses": _copy(con, out, "buses", BUSES),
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
            "whys": _copy(con, out, "whys", """
                WITH w AS (SELECT rid, message_time AS m, coalesce(ts_late_reason, loc_late_reason) AS why
                  FROM u SEMI JOIN keep USING (rid)
                  WHERE coalesce(ts_late_reason, loc_late_reason) IS NOT NULL)
                SELECT rid, epoch(m), why FROM w
                QUALIFY why IS DISTINCT FROM lag(why) OVER (PARTITION BY rid ORDER BY m)"""),
            "coaches": _copy(con, out, "coaches", """
                SELECT rid, tpl, epoch(message_time), length FROM u SEMI JOIN keep USING (rid)
                WHERE length > 0 QUALIFY length IS DISTINCT FROM
                  lag(length) OVER (PARTITION BY rid, tpl ORDER BY message_time)"""),
            "stations": _copy(con, out, "stations", """
                SELECT crs, any_value(name) FROM st WHERE name IS NOT NULL
                  AND tpl IN (SELECT DISTINCT tpl FROM p WHERE pt_arr IS NOT NULL OR pt_dep IS NOT NULL)
                GROUP BY crs"""),
            "minutes": _copy(con, out, "minutes", """
                SELECT DISTINCT ceil(epoch(message_time) / 60)::BIGINT FROM u"""),
            # the same rules as connections/build.py; passenger_break_it.py compares the two
            "firsts": _copy(con, out, "firsts", f"""
                WITH f AS (SELECT rid, toc, message_time AS m FROM s
                  WHERE coalesce(is_passenger, false) AND coalesce(train_cat, '') NOT IN {NOT_TRAINS}
                  QUALIFY row_number() OVER (PARTITION BY rid ORDER BY message_time) = 1)
                SELECT p.rid, p.tpl, epoch(p.pt_arr)::BIGINT, epoch(p.pt_dep)::BIGINT, epoch(f.m),
                       f.toc, p.rid[:8]::INT
                FROM p JOIN f ON f.rid = p.rid AND f.m = p.message_time
                WHERE p.pt_arr IS NOT NULL OR p.pt_dep IS NOT NULL"""),
            "reports": _copy(con, out, "reports", f"""
                SELECT rid, t, act, tpl, event, late FROM ({LATE}) SEMI JOIN keep USING (rid)"""),
            "arrivals": _copy(con, out, "arrivals", f"""
                SELECT tpl, rid[:8]::INT, min(t), arg_min(act, t), arg_min(late, t) FROM ({LATE})
                WHERE event = 'arr' AND tpl IN (SELECT tpl FROM st) GROUP BY rid, tpl"""),
            "cancels": _copy(con, out, "cancels", """
                SELECT tpl, rid[:8]::INT, min(epoch(message_time)) FROM p
                WHERE cancelled AND tpl IN (SELECT tpl FROM st) GROUP BY rid, tpl"""),
        }  # fmt: skip
        if has_joins:
            n["joins"] = _copy(
                con,
                out,
                "joins",
                """
                SELECT main_rid, assoc_rid, category, tiploc, epoch(message_time),
                       (coalesce(is_cancelled, false) OR coalesce(is_deleted, false))::INT
                FROM j WHERE category IN ('JJ', 'VV')""",
            )
            n["turns"] = _copy(con, out, "turns", """
                SELECT main_rid, assoc_rid, tiploc, epoch(message_time),
                       (coalesce(is_cancelled, false) OR coalesce(is_deleted, false))::INT
                FROM j WHERE category = 'NP' AND main_rid IN (FROM keep) AND assoc_rid IN (FROM keep)""")  # fmt: skip
        n["visits"] = out.execute(
            "INSERT INTO visits SELECT rid, crs, arr, dep, min(seen) FROM calls "
            "WHERE crs IS NOT NULL GROUP BY rid, crs, arr, dep"
        ).rowcount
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


TIMETABLE_AFTER_S = 45 * 60  # a day's list starts to come in about an hour after midnight
QUIET_MIN = 15  # a silence this long in the night can have lost part of a day's list


def missed_night(con: sqlite3.Connection, now: float) -> bool:
    """Did a live board begin, or fall silent for a while, as today's list was coming in? A feed
    that carries on from where it was fills the silence in, and then this is over."""
    since = con.execute("SELECT v FROM meta WHERE k = 'since'").fetchone()
    if since is None:
        return False  # recorded days are whole
    midnight = datetime.fromtimestamp(now, LONDON).replace(hour=0, minute=0, second=0, microsecond=0)  # fmt: skip
    begin = midnight.timestamp() + TIMETABLE_AFTER_S
    if float(since[0]) > begin:
        return True
    first = int(begin // 60)
    end = min(int(now // 60), first + 195)  # until 4 in the morning
    rows = con.execute("SELECT m FROM minutes WHERE m BETWEEN ? AND ? ORDER BY m", (first, end))
    at = [first, *(r[0] for r in rows), end]
    return any(b - a > QUIET_MIN for a, b in zip(at, at[1:], strict=False))


class Board:
    """Read-only queries, each bounded by `now`."""

    def __init__(self, path: Path):
        self.con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, check_same_thread=False)
        self.con.row_factory = sqlite3.Row
        self.live = bool(
            self.con.execute("SELECT 1 FROM sqlite_master WHERE name = 'filled'").fetchone()
        )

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

    def silence(self, now: int, windows: tuple[int, ...]) -> dict:
        """Minutes since the last message, and the longest silence inside each window, counting the
        one still running. The board starts with the first day, so a window reaching back before
        its first message only counts from there."""
        m, widest = now // 60, max(windows)
        r = self.con.execute(
            "SELECT m FROM minutes WHERE m <= ? AND m >= coalesce((SELECT max(m) FROM minutes "
            "WHERE m <= ?), 0) ORDER BY m",
            (m, m - widest),
        )
        seen = [x[0] for x in r]
        if not seen:
            return {"age": 1e6, **dict.fromkeys(windows, float(widest))}
        out = {"age": float(m - seen[-1])}
        for w in windows:
            k = next((i for i, x in enumerate(seen) if x >= m - w), len(seen))
            part = [*seen[max(k - 1, 0) :], m]
            out[w] = float(max((b - a for a, b in zip(part, part[1:], strict=False)), default=0))
        return out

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
        filled = self.live and self.con.execute("SELECT 1 FROM filled WHERE rid = ?", (rid,)).fetchone()  # fmt: skip
        latest: dict[tuple, dict] = {}
        for e in self._all(
            "SELECT * FROM events WHERE rid = ? AND t <= ? ORDER BY t, rowid", (rid, now)
        ):
            latest[(e["tpl"], e["arr"], e["dep"], e["event"])] = e
        cars = {
            c["tpl"]: c["n"]
            for c in self._all(
                "SELECT tpl, n FROM coaches WHERE rid = ? AND t <= ? ORDER BY t, rowid", (rid, now)
            )
        }
        why = self.con.execute(
            "SELECT reason FROM whys WHERE rid = ? AND t <= ? ORDER BY t DESC, rowid DESC LIMIT 1",
            (rid, now),
        ).fetchone()
        for c in calls:
            c["coaches"] = cars.get(c["tpl"])
            c["filled"] = bool(filled)
            for ev in ("arr", "dep"):
                e = latest.get((c["tpl"], c["arr"], c["dep"], ev), {})
                c[f"{ev}_actual"] = None if e.get("removed") else e.get("actual")
                c[f"{ev}_est"] = e.get("est")
                c[f"{ev}_delayed"] = bool(e.get("delayed"))
                c[f"{ev}_plat"] = e.get("plat")
        return {**t[0], "late_reason": why and why[0], "calls": calls} if calls else None

    def joined(self, one: str, two: str, tpl: str, now: int) -> bool:
        """Whether the two trains join or split at the place, by the newest message about them."""
        r = self.con.execute(
            "SELECT off FROM joins WHERE tpl = ? AND t <= ? AND ((a = ? AND z = ?) OR (a = ? AND z = ?)) "
            "ORDER BY t DESC, rowid DESC LIMIT 1",
            (tpl, now, one, two, two, one),
        ).fetchone()
        return r is not None and not r["off"]

    def previous(self, rid: str, tpl: str, now: int) -> str | None:
        """The trip this train's vehicle makes before it, by the newest message about the link."""
        r = self.con.execute(
            "SELECT a, off FROM turns WHERE z = ? AND tpl = ? AND t <= ? AND EXISTS (SELECT 1 FROM trains "
            "WHERE trains.rid = turns.a AND seen <= ?) ORDER BY t DESC, rowid DESC LIMIT 1",
            (rid, tpl, now, now),
        ).fetchone()
        return None if r is None or r["off"] else r["a"]

    def candidates(
        self,
        crs: str,
        by: str,
        lo: int,
        hi: int,
        now: int,
        dest: str | None = None,
        waiting: bool = False,
    ) -> list[str]:
        """Trains planned at the station in the window in any version known at `now`, and with
        `dest` only those that also call there. With `waiting`, one planned
        before `now` is left out once it has a departure report."""
        col = "dep" if by == "dep" else "arr"
        sql = (
            f"SELECT rid, {col} FROM visits c WHERE crs = ? AND {col} BETWEEN ? AND ? "
            "AND seen <= ? "
        )
        args: tuple = (crs, lo, hi, now)
        if dest:
            sql += "AND EXISTS (SELECT 1 FROM visits d WHERE d.rid = c.rid AND d.crs = ?) "
            args += (dest,)
        if waiting:
            sql += (
                "AND (dep >= ? OR NOT EXISTS (SELECT 1 FROM events e WHERE e.rid = c.rid "
                "AND e.event = 'dep' AND e.dep = c.dep AND e.actual IS NOT NULL AND e.t <= ?)) "
            )
            args += (now, now)
        rows = self.con.execute(sql + f"ORDER BY {col}, rid", args)
        return list(dict.fromkeys(r[0] for r in rows))

    def numbered(self, number: str, days: list[str], now: int) -> list[str]:
        """Trains with this number on these days (YYYYMMDD). Trains in different places share one."""
        sql = "SELECT DISTINCT rid FROM trains WHERE headcode = ? AND seen <= ? AND substr(rid, 1, 8) IN (?, ?)"
        return [r[0] for r in self.con.execute(sql, (number, now, *days))]

    def timetable(self, o: str, d: str, lo: int, hi: int, now: int) -> list[dict]:
        """Direct trains between two stations by the timetable alone: no live times, so a whole
        day is quick to read."""
        rows = self._all(
            "SELECT v.rid, v.dep, z.arr, (SELECT toc FROM trains t WHERE t.rid = v.rid AND t.seen <= ? "
            "ORDER BY t.seen DESC LIMIT 1) AS toc, (SELECT headcode FROM trains t WHERE t.rid = v.rid "
            "AND t.seen <= ? ORDER BY t.seen DESC LIMIT 1) AS headcode FROM visits v JOIN visits z "
            "ON z.rid = v.rid AND z.crs = ? AND z.arr > v.dep WHERE v.crs = ? AND v.dep BETWEEN ? AND ? "
            "AND v.seen <= ? AND z.seen <= ? ORDER BY v.seen, z.seen, z.arr DESC",
            (now, now, d, o, lo, hi, now, now),
        )
        return list({r["rid"]: r for r in rows}.values())  # its newest times win

    def bus_runs(self, crs: str, ev: str, lo: int, hi: int, now: int) -> list[list[dict]]:
        """The stops of each replacement bus at a station in the window. A board made before buses
        were kept has none."""
        if not self.con.execute("SELECT 1 FROM sqlite_master WHERE name = 'buses'").fetchone():
            return []
        when = {"dep": "dep", "arr": "arr"}[ev]
        rids = self.con.execute(
            f"SELECT DISTINCT rid FROM buses WHERE crs = ? AND {when} BETWEEN ? AND ? AND seen <= ?",  # noqa: S608
            (crs, lo, hi, now),
        ).fetchall()
        runs = [
            self._all(
                "SELECT * FROM buses WHERE rid = ? AND seen = (SELECT max(seen) FROM buses "
                "WHERE rid = ? AND seen <= ?) ORDER BY seq",
                (rid, rid, now),
            )
            for (rid,) in rids
        ]
        return [r for r in runs if not any(c["deleted"] for c in r)]

    def bus(self, rid: str, now: int) -> list[dict]:
        """The stops of one replacement bus, or none when it isn't known or was taken out."""
        r = self.con.execute("SELECT crs, min(dep) FROM buses WHERE rid = ? AND seen <= ? AND dep IS NOT NULL AND crs IS NOT NULL", (rid, now)).fetchone()  # noqa: E501  # fmt: skip
        if r is None or r[0] is None:
            return []
        runs = self.bus_runs(r[0], "dep", r[1], r[1], now)
        return next((x for x in runs if x[0]["rid"] == rid), [])

    def buses(self, o: str, d: str | None, lo: int, hi: int, now: int) -> list[dict]:
        """Replacement buses leaving `o` in the window, to `d` or to their last stop."""
        found = []
        for calls in self.bus_runs(o, "dep", lo, hi, now):
            a = next((c for c in calls if c["crs"] == o and lo <= (c["dep"] or 0) <= hi), None)
            rest = [c for c in calls if a and c["seq"] > a["seq"] and c["arr"] is not None]
            z = next((c for c in rest if c["crs"] == d), None) if d else rest[-1] if rest else None
            if z and not (a["cancelled"] or z["cancelled"]):
                found.append({"rid": a["rid"], "toc": a["toc"], "dep": a["dep"], "arr": z["arr"],
                              "to": z["crs"]})  # fmt: skip
        return sorted(found, key=lambda x: (x["dep"], x["arr"], x["rid"]))

    def close(self) -> None:
        self.con.close()

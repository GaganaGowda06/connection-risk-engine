# ruff: noqa: E501, S608  (table names are ours; values are always bound parameters)
"""Keep the train board up to date from the feed's messages as they arrive.

The rows are the ones board.py makes from a recorded day, one message at a time, so the site reads
a live board and a recorded one the same way. The message parser is the archive's own
(ingest/darwin_pport.py). A message from the live feed is JSON and is turned into the same element
first. The place in the feed is saved in the same transaction as the rows, so a stop or a crash
never loses a message or counts one twice.
"""

import json
import math
import sqlite3
import time
from collections import Counter, OrderedDict
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import duckdb
from lxml import etree

from rail_risk.ingest import darwin_pport as D
from rail_risk.passenger.board import INDEXES, NOT_TRAINS, STATION_REF, TABLES
from rail_risk.passenger.clock import LONDON

# child elements that hold text. Everything else that is a plain value is an attribute.
TEXT = {"LateReason", "cancelReason", "plat", "length", "suppr"}
KEEP_DAYS = 2  # a board holds yesterday and today, and what is already known of tomorrow
HELD_TRAINS = 40_000  # what is remembered of each train between messages; the rest is read back
TRUE_TRAINS = {x.strip("' ") for x in NOT_TRAINS.strip("()").split(",")}
LIVE_TABLES = {
    "feed": "part INTEGER PRIMARY KEY, next INT",
    # the first arrival and the first cancellation of a train at a place are counted once
    "once": "rid TEXT, tpl TEXT, what TEXT, PRIMARY KEY (rid, tpl, what)",
}
EXTRA_INDEXES = (
    "CREATE INDEX ix_arrivals_t ON arrivals (day)",
    "CREATE INDEX ix_cancels_t ON cancels (day)",
    "CREATE INDEX ix_turns_a ON turns (a)",
)
_PARSER = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False)


def from_json(payload: dict[str, Any]) -> etree._Element:
    """The live feed's JSON as the element the archive has for the same message."""
    return _element("Pport", payload)


def _element(name: str, value: Any) -> etree._Element:
    el = etree.Element(name)
    if not isinstance(value, dict):
        el.text = None if value is None else str(value)
        return el
    for k, v in value.items():
        if k == "":
            el.text = str(v)
        elif isinstance(v, list | dict) or k in TEXT:
            for x in v if isinstance(v, list) else [v]:
                el.append(_element(k, x))
        elif v is not None:
            el.set(k, str(v))
    if name == "schedule":
        _in_order(el)
    return el


def _in_order(el: etree._Element) -> None:
    """The JSON groups a train's stops by kind, which loses their order. The times put them back.
    A trip can cross midnight, and can start part way when its first stops are cancelled, so the
    day is cut at the longest gap between two stops: the trip begins after it."""
    points = [c for c in el if c.tag in D.POINT_KINDS]
    at = {}
    for p in points:
        text = next((p.get(k) for k in ("wta", "wtp", "wtd", "pta", "ptd") if p.get(k)), None)
        if text is None:
            return  # nothing to order it by
        at[p] = D.clock_secs(text)
    clock = sorted(set(at.values()))
    if not clock:
        return
    gaps = [(b - a, b) for a, b in zip(clock, clock[1:], strict=False)]
    gaps.append((clock[0] + D.DAY - clock[-1], clock[0]))
    start = max(gaps)[1]
    rank = {"OR": 0, "OPOR": 0, "DT": 2, "OPDT": 2}
    for p in points:
        el.remove(p)
    el.extend(sorted(points, key=lambda p: ((at[p] - start) % D.DAY, rank.get(p.tag, 1))))


def from_xml(doc: bytes) -> etree._Element:
    return etree.fromstring(doc, _PARSER)


class _Rows:
    """What the parser writes to: rows of one message, in the order it gives them."""

    def __init__(self) -> None:
        self.rows: list[tuple[str, dict]] = []
        self.counts: Counter = Counter()

    def add(self, table: str, ssd: date | None, row: dict) -> None:
        if ssd is None:
            self.counts["no_day"] += 1
        else:
            self.rows.append((table, row))


class LiveBoard:
    """Writes the board. One process writes; any number of others read."""

    def __init__(self, path: Path, station_ref: Path = STATION_REF) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        new = not path.exists()
        self.con = sqlite3.connect(path, isolation_level=None)
        self.con.execute("PRAGMA journal_mode=WAL")
        self.con.execute("PRAGMA synchronous=NORMAL")
        self.con.execute("BEGIN")
        if new:
            for name, cols in {**TABLES, **LIVE_TABLES}.items():
                self.con.execute(f"CREATE TABLE {name} ({cols})")
            for sql in (*INDEXES, *EXTRA_INDEXES):
                self.con.execute(sql)
        elif not self.con.execute("SELECT 1 FROM sqlite_master WHERE name = 'feed'").fetchone():
            self.con.execute("ROLLBACK")
            raise ValueError(
                f"{path} was built from recorded days: give the live board its own file"
            )
        elif not self.con.execute("SELECT 1 FROM sqlite_master WHERE name = 'buses'").fetchone():
            self.con.execute(f"CREATE TABLE buses ({TABLES['buses']})")  # a file from before buses
            for sql in INDEXES:
                if " ON buses " in sql:
                    self.con.execute(sql)
        rows = duckdb.sql(
            "SELECT tiploc, any_value(crs), any_value(coalesce(station_name, naptan_name)) "
            f"FROM '{station_ref}' WHERE crs IS NOT NULL GROUP BY tiploc"
        ).fetchall()
        self.places = {t: (crs, name) for t, crs, name in rows}
        # every station can be searched from the start: on a quiet day few have a train
        self.con.executemany(
            "INSERT OR IGNORE INTO stations VALUES (?, ?)",
            sorted({crs: name for crs, name in self.places.values() if name}.items()),
        )
        self.days = {r[0] for r in self.con.execute("SELECT DISTINCT day FROM firsts")}
        self.trains: OrderedDict[str, dict] = OrderedDict()
        self.minute = None
        r = self.con.execute("SELECT v FROM meta WHERE k = 'since'").fetchone()
        self.since = float(r[0]) if r else None
        r = self.con.execute("SELECT max(m) FROM minutes").fetchone()
        self.last = (r[0] or 0) * 60.0
        self.counts: Counter = Counter()

    # ---- the feed's place

    def next_offset(self, part: int = 0) -> int | None:
        r = self.con.execute("SELECT next FROM feed WHERE part = ?", (part,)).fetchone()
        return r and r[0]

    def commit(self) -> None:
        self._meta()
        self.con.execute("COMMIT")
        self.con.execute("BEGIN")

    def close(self) -> None:
        self._meta()
        self.con.execute("COMMIT")
        self.con.close()

    def _meta(self) -> None:
        # a few of tomorrow's trains are known today, but its timetable comes in the night
        today = int(datetime.fromtimestamp(self.last, LONDON).strftime("%Y%m%d"))
        days = sorted(d for d in self.days if d <= today)
        text = [f"{str(d)[:4]}-{str(d)[4:6]}-{str(d)[6:]}" for d in days]
        self.con.execute(
            "INSERT OR REPLACE INTO meta VALUES ('board', ?)", (json.dumps({"days": text}),)
        )

    # ---- one message

    def take(self, root: etree._Element, part: int = 0, offset: int | None = None) -> bool:
        """Write one message. False when it was already written or can't be read."""
        if offset is not None:
            due = self.next_offset(part)
            if due is not None and offset < due:
                self.counts["seen_before"] += 1
                return False
            self.con.execute("INSERT OR REPLACE INTO feed VALUES (?, ?)", (part, offset + 1))
        try:
            us, ordinal, *_ = D.parse_message_time(root.get("ts"))
        except (TypeError, ValueError, AttributeError):
            self.counts["unreadable"] += 1
            return False
        if self.since is None:
            self.since = us / 1e6
            self.con.execute("INSERT INTO meta VALUES ('since', ?)", (str(self.since),))
        self.last = max(self.last, us / 1e6)
        msg = {"us": us, "ordinal": ordinal, "origin": None}
        got = _Rows()
        for ur in root:
            if D.local_name(ur.tag) != "uR":
                continue
            msg["origin"] = ur.get("updateOrigin")
            for el in ur:
                handle = D.HANDLERS.get(D.local_name(el.tag))
                if handle is None:
                    continue
                before = len(got.rows)
                try:
                    handle(el, msg, got, "live")
                except (ValueError, TypeError, AttributeError, KeyError):
                    del got.rows[before:]  # half a train is worse than none
                    self.counts["unreadable"] += 1
        self._write(got.rows, us / 1e6)
        self.counts["messages"] += 1
        return True

    def _write(self, rows: list[tuple[str, dict]], t: float) -> None:
        points: dict[str, list[dict]] = {}
        for table, r in rows:
            if table == "schedule_points":
                points.setdefault(r["rid"], []).append(r)
        for table, r in rows:
            if table == "schedules":
                self._schedule(r, points.get(r["rid"], []), t)
            elif table == "stop_updates":
                self._update(r, t)
            elif table == "associations":
                self._link(r, t)

    def _put(self, table: str, *values) -> None:
        self.con.execute(f"INSERT INTO {table} VALUES ({','.join('?' * len(values))})", values)

    def _first_time(self, rid: str, tpl: str, what: str) -> bool:
        if tpl not in self.places:
            return False
        got = self.con.execute("INSERT OR IGNORE INTO once VALUES (?, ?, ?)", (rid, tpl, what))
        return got.rowcount == 1

    def _train(self, rid: str) -> dict:
        """What is already written about a train, from memory or read back from the board."""
        s = self.trains.get(rid)
        if s is not None:
            self.trains.move_to_end(rid)
            return s
        q = self.con.execute
        s = {
            "kept": bool(q("SELECT 1 FROM trains WHERE rid = ?", (rid,)).fetchone()),
            "first": bool(q("SELECT 1 FROM firsts WHERE rid = ?", (rid,)).fetchone()),
            "visits": {tuple(r) for r in q("SELECT crs, arr, dep FROM visits WHERE rid = ?", (rid,))},
            "stops": {tuple(r[:4]): tuple(r[4:]) for r in q(
                "SELECT tpl, arr, dep, event, est, actual, delayed, plat, removed FROM events "
                "WHERE rid = ? ORDER BY rowid", (rid,))},
            "cars": dict(q("SELECT tpl, n FROM coaches WHERE rid = ? ORDER BY rowid", (rid,)).fetchall()),
            "why": (q("SELECT reason FROM whys WHERE rid = ? ORDER BY rowid DESC LIMIT 1", (rid,)).fetchone() or [None])[0],
            "waiting": [],
        }  # fmt: skip
        self.trains[rid] = s
        if len(self.trains) > HELD_TRAINS:
            self.trains.popitem(last=False)
        return s

    def _schedule(self, r: dict, points: list[dict], t: float) -> None:
        if r["is_passenger"] and r["train_cat"] == "BR":
            self._bus(r, points, t)
        if (
            r["deleted"]
            and self.con.execute("SELECT 1 FROM buses WHERE rid = ?", (r["rid"],)).fetchone()
        ):
            self._put(
                "buses", r["rid"], t, r["toc"], 1, -1, None, None, None, 0
            )  # it may come without its stops
        rid, s = r["rid"], self._train(r["rid"])
        passenger = r["is_passenger"] and (r["train_cat"] or "") not in TRUE_TRAINS
        day = int(rid[:8])
        stops = [
            (p["seq"], p["tpl"], _s(p["pt_arr"]), _s(p["pt_dep"]), int(p["cancelled"]))
            for p in points
        ]
        public = [x for x in stops if x[2] is not None or x[3] is not None]
        if passenger and not s["first"]:
            s["first"] = True
            self.days.add(day)
            for _, tpl, arr, dep, _ in public:
                self._put("firsts", rid, tpl, arr, dep, t, r["toc"], day)
        for _, tpl, *_, gone in stops:
            if gone and self._first_time(rid, tpl, "off"):
                self._put("cancels", tpl, day, t)
        head = (rid, t, r["toc"], r["train_id"], int(r["deleted"]), r["cancel_reason"])
        version = (head, public)
        if not s["kept"]:
            if not (passenger and r["is_active"]):
                s["waiting"].append(version)  # it may still turn out to be a passenger train
                return
            s["kept"] = True
            for old in s["waiting"]:
                self._version(s, *old)
            s["waiting"] = []
        self._version(s, *version)

    def _bus(self, r: dict, points: list[dict], t: float) -> None:
        for p in points:
            crs, arr, dep = self.places.get(p["tpl"], (None,))[0], _s(p["pt_arr"]), _s(p["pt_dep"])
            if crs and (arr is not None or dep is not None):
                gone = int(p["cancelled"])
                self._put("buses", r["rid"], t, r["toc"], int(r["deleted"]), p["seq"], crs, arr, dep, gone)  # fmt: skip

    def _version(self, s: dict, head: tuple, public: list[tuple]) -> None:
        rid, t = head[:2]
        self._put("trains", *head)
        for seq, tpl, arr, dep, gone in public:
            crs = self.places.get(tpl, (None, None))[0]
            self._put("calls", rid, t, seq, crs, tpl, arr, dep, gone)
            if crs is None:
                continue
            if (crs, arr, dep) not in s["visits"]:
                s["visits"].add((crs, arr, dep))
                self._put("visits", rid, crs, arr, dep, t)

    def _update(self, r: dict, t: float) -> None:
        minute = math.ceil(t / 60)
        if minute != self.minute:
            self.minute = minute
            self.con.execute("INSERT OR IGNORE INTO minutes VALUES (?)", (minute,))
        rid, tpl, ev, s = r["rid"], r["tpl"], r["event"], self._train(r["rid"])
        actual = _s(r.get("actual"))
        if actual is not None:
            plan = {
                "arr": r.get("pt_arr") or r.get("wt_arr"),
                "dep": r.get("pt_dep") or r.get("wt_dep"),
            }.get(ev, r.get("wt_pass"))
            late = None if plan is None else actual - _s(plan)
            if late is not None and abs(late) <= 43200:
                if ev == "arr" and self._first_time(rid, tpl, "in"):
                    self._put("arrivals", tpl, int(rid[:8]), t, actual, late)
                if s["kept"]:
                    self._put("reports", rid, t, actual, tpl, ev, late)
        if not s["kept"]:
            return
        why = r["ts_late_reason"] if r["ts_late_reason"] is not None else r["loc_late_reason"]
        if why is not None and why != s["why"]:
            s["why"] = why
            self._put("whys", rid, t, why)
        n = r["length"]
        if n and n > 0 and s["cars"].get(tpl) != n:
            s["cars"][tpl] = n
            self._put("coaches", rid, tpl, t, n)
        arr, dep = _s(r.get("pt_arr")), _s(r.get("pt_dep"))
        if ev not in ("arr", "dep") or (arr is None and dep is None):
            return
        plat = None if r["plat_suppressed"] or r["suppressed"] else r["plat"]
        new = (
            _s(r.get("est")),
            actual,
            int(bool(r.get("delayed"))),
            plat,
            int(bool(r.get("actual_removed"))),
        )
        if s["stops"].get((tpl, arr, dep, ev)) != new:
            s["stops"][tpl, arr, dep, ev] = new
            est, act, delayed, plat, removed = new
            self._put(
                "events", rid, tpl, arr, dep, ev, math.ceil(t), est, act, delayed, plat, removed
            )

    def _link(self, r: dict, t: float) -> None:
        off = int(r["is_cancelled"] or r["is_deleted"])
        a, z, tpl = r["main_rid"], r["assoc_rid"], r["tiploc"]
        if r["category"] in ("JJ", "VV"):
            self._put("joins", a, z, r["category"], tpl, t, off)
        elif r["category"] == "NP":
            self._put("turns", a, z, tpl, t, off)

    # ---- housekeeping

    def forget(self, today: date, keep_days: int = KEEP_DAYS) -> int:
        """Drop trains from days nobody can travel on any more, so the file stops growing."""
        last = today - timedelta(days=keep_days)
        rid, day, n = f"{last:%Y%m%d}", int(f"{last:%Y%m%d}"), 0
        for table, col in (("trains", "rid"), ("calls", "rid"), ("visits", "rid"), ("events", "rid"), ("whys", "rid"),
                           ("coaches", "rid"), ("buses", "rid"), ("firsts", "rid"), ("reports", "rid"), ("once", "rid"), ("joins", "a"), ("turns", "a")):  # fmt: skip
            n += self.con.execute(f"DELETE FROM {table} WHERE {col} < ?", (rid,)).rowcount
        for table in ("arrivals", "cancels"):
            n += self.con.execute(f"DELETE FROM {table} WHERE day < ?", (day,)).rowcount
        old = int(time.mktime(last.timetuple())) // 60
        self.con.execute("DELETE FROM minutes WHERE m < ?", (old,))
        self.days = {d for d in self.days if d >= day}
        self.trains.clear()
        return n


def _s(us: int | None) -> int | None:
    """Microseconds from the parser to whole seconds, as the board keeps them."""
    return None if us is None else us // 1_000_000

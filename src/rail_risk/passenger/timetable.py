# ruff: noqa: E501
"""Trains on days that are still to come, from the national timetable file.

`build` turns the timetable ZIP (the MCA, MSN and ALF files, RSPS5046 layout) into a small SQLite
file. `plan` lists the journeys of one day, direct or with up to two changes, and with a walk or a Tube ride
between two stations where the file lists one. It is the timetable only: nothing
here is live, no model reads it, and the page says how old the file is.

A service can have several versions for one day. The one that counts is the lowest letter:
C cancelled, N new, O changed for a while, P permanent.

    python -m rail_risk.passenger.timetable data/raw/dtd/RJTTF995.ZIP
"""

import os
import sqlite3
import sys
import zipfile
from bisect import bisect_left
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

from rail_risk.ingest.mct import parse_msn_header
from rail_risk.passenger.clock import LONDON

TIMETABLE = Path("data/interim/passenger/timetable.sqlite")
AHEAD_DAYS = 84  # twelve weeks, the usual time ahead that the timetable is settled for
NOT_SHOWN = {b"SS", b"BS"}  # ships and ordinary buses
MAX_WAIT = 60  # minutes at a change
LINKS = {
    "WALK": "walk", "TUBE": "Tube", "METRO": "metro or tram", "TRAM": "metro or tram", "TRANSFER": "cross town",
}  # ways between two stations that are not trains; a transfer names no one way  # fmt: skip
DAY = 1440
WORTH_IT = 10  # minutes a second change has to save


def _rid(uid: str, on: date) -> str:
    """The day and the timetable's own number, whose first letter becomes its character code."""
    return f"{on:%Y%m%d}{ord(uid[0]):02d}{uid[1:]}"


def _minute(raw: bytes) -> int | None:
    """A public time. 0000 means that there is none."""
    return None if raw == b"0000" else int(raw[:2]) * 60 + int(raw[2:])


def _links(raw: bytes) -> list[tuple]:
    """Walks and Tube rides between stations. The file lists each once, and they work both ways."""
    out = []
    for line in raw.decode("latin-1").splitlines():
        if not line.startswith("M="):
            continue
        x = dict(part.split("=", 1) for part in line.split(","))
        if x["M"] in LINKS and "F" not in x and "U" not in x:
            s, e = (int(x[k][:2]) * 60 + int(x[k][2:]) for k in ("S", "E"))
            for a, b in ((x["O"], x["D"]), (x["D"], x["O"])):
                out.append((a, b, LINKS[x["M"]], int(x["T"]), s, e, x["R"]))
    return out


def build(source: Path, dest: Path = TIMETABLE, start: date | None = None) -> dict:
    with zipfile.ZipFile(source) as z:
        names = {n[-3:]: n for n in z.namelist()}
        msn = z.read(names["MSN"])
        made = parse_msn_header(msn)["generated_date"]
        places, named = {}, []
        for line in msn.decode("latin-1").splitlines():
            if line[:1] == "A" and "FILE-SPEC" not in line and line[49:52].strip():
                places[line[36:43].strip().encode()] = line[49:52]
                name = line[5:31].strip().removesuffix(" EL").title()
                named.append((line[36:43].strip(), line[49:52], name))
        start = max(start or date.today(), date.fromisoformat(made))
        end = start + timedelta(days=AHEAD_DAYS)
        lo, hi = f"{start - timedelta(days=1):%y%m%d}".encode(), f"{end:%y%m%d}".encode()
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(".building")
        tmp.unlink(missing_ok=True)
        con = sqlite3.connect(tmp)
        con.executescript(
            "PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF;"
            "CREATE TABLE services (id INTEGER PRIMARY KEY, uid TEXT, lo TEXT, hi TEXT, days TEXT, stp TEXT, toc TEXT, bus INT, hc TEXT);"
            "CREATE TABLE calls (crs TEXT, id INT, seq INT, arr INT, dep INT, plat TEXT, tpl TEXT);"
            "CREATE TABLE links (a TEXT, b TEXT, how TEXT, minutes INT, lo INT, hi INT, days TEXT);"
            "CREATE TABLE hubs (crs TEXT PRIMARY KEY);"
            "CREATE TABLE places (tpl TEXT PRIMARY KEY, crs TEXT, name TEXT);"
            "CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT);"
        )
        con.executemany("INSERT OR IGNORE INTO places VALUES (?,?,?)", named)
        if "ALF" in names:
            con.executemany(
                "INSERT INTO links VALUES (?,?,?,?,?,?,?)", _links(z.read(names["ALF"]))
            )
        services, calls, sid, now, seq, last = [], [], 0, None, 0, 0

        def flush() -> None:
            con.executemany("INSERT INTO services VALUES (?,?,?,?,?,?,?,?,?)", services)
            con.executemany("INSERT INTO calls VALUES (?,?,?,?,?,?,?)", calls)
            services.clear()
            calls.clear()

        with z.open(names["MCA"]) as f:
            for line in f:
                kind = line[:2]
                if kind == b"BS":
                    now = None
                    a, b = line[9:15], line[15:21]
                    if line[2:3] == b"D" or b < lo or a > hi:
                        continue
                    sid, seq, last = sid + 1, 0, 0
                    row = [sid, line[3:9].decode(), a.decode(), b.decode(), line[21:28].decode(), line[79:80].decode(), "", int(line[30:32] == b"BR"), line[32:36].decode().strip()]  # fmt: skip
                    services.append(row)
                    now = None if line[30:32] in NOT_SHOWN else row
                elif now is None:
                    continue
                elif kind == b"BX":
                    now[6] = line[11:13].decode()
                elif kind in (b"LO", b"LI", b"LT"):
                    arr = _minute(line[25:29]) if kind == b"LI" else _minute(line[15:19]) if kind == b"LT" else None  # fmt: skip
                    dep = _minute(line[29:33]) if kind == b"LI" else _minute(line[15:19]) if kind == b"LO" else None  # fmt: skip
                    seq += 1
                    tpl = line[2:9].strip()
                    crs = places.get(tpl)
                    if crs is None or (arr is None and dep is None):
                        continue
                    # after midnight the clock starts again, and the journey does not
                    if arr is not None:
                        arr += DAY * ((last - arr + DAY - 1) // DAY) if arr < last else 0
                        last = arr
                    if dep is not None:
                        dep += DAY * ((last - dep + DAY - 1) // DAY) if dep < last else 0
                        last = dep
                    plat = line[33:36] if kind == b"LI" else line[19:22]
                    calls.append(
                        (crs, sid, seq, arr, dep, plat.decode().strip() or None, tpl.decode())
                    )
                if len(calls) >= 200_000:
                    flush()
        flush()
        con.executescript(
            "CREATE INDEX ix_calls ON calls (crs, id); CREATE INDEX ix_of ON calls (id, seq);"
            "CREATE INDEX ix_uid ON services (uid);"
            "INSERT INTO hubs SELECT crs FROM calls GROUP BY crs ORDER BY count(*) DESC LIMIT 250;"
        )
        con.executemany("INSERT INTO meta VALUES (?, ?)", [("made", made), ("first", str(start)), ("last", str(end))])  # fmt: skip
        con.commit()
        n = {"services": sid, "calls": con.execute("SELECT count(*) FROM calls").fetchone()[0]}
        con.close()
    os.replace(tmp, dest)
    return n


class Timetable:
    def __init__(self, path: Path):
        self.con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, check_same_thread=False)
        self.meta = dict(self.con.execute("SELECT k, v FROM meta"))
        self.hubs = {r[0] for r in self.con.execute("SELECT crs FROM hubs")}
        self._kept: dict = {}

    def covers(self, on: date) -> bool:
        return self.meta["first"] <= str(on) <= self.meta["last"]

    def places(self) -> list[tuple[str, str, str]]:
        """(place code, station code, name) for every station in the file."""
        if not self.con.execute("SELECT 1 FROM sqlite_master WHERE name = 'places'").fetchone():
            return []  # a file from before they were kept
        return [tuple(r) for r in self.con.execute("SELECT tpl, crs, name FROM places")]

    def runs(self, on: date) -> list[dict]:
        """Every train that sets off on the day, under the id the live feed gives it: the day and
        the timetable's own number, whose first letter becomes its character code."""
        if not any(c[1] == "tpl" for c in self.con.execute("PRAGMA table_info(calls)")):
            return []  # a file from before places were kept
        key, wd = f"{on:%y%m%d}", on.weekday() + 1
        best: dict[str, tuple] = {}
        for i, uid, stp, toc, bus, hc in self.con.execute(
            "SELECT id, uid, stp, toc, bus, hc FROM services WHERE lo <= ? AND hi >= ? AND substr(days, ?, 1) = '1'",
            (key, key, wd),
        ):
            if uid not in best or stp < best[uid][1]:
                best[uid] = (i, stp, toc, bus, hc)
        midnight = datetime(on.year, on.month, on.day)

        def at(m: int | None) -> int | None:
            return (
                None
                if m is None
                else int((midnight + timedelta(minutes=m)).replace(tzinfo=LONDON).timestamp())
            )

        out = []
        for uid, (i, stp, toc, bus, hc) in best.items():
            if stp == "C" or bus or not toc:
                continue
            calls = self.con.execute(
                "SELECT seq, tpl, arr, dep FROM calls WHERE id = ? ORDER BY seq", (i,)
            )
            stops = [(seq, tpl, at(a), at(d)) for seq, tpl, a, d in calls]
            if len(stops) > 1:
                out.append(
                    {
                        "rid": _rid(uid, on),
                        "toc": toc,
                        "headcode": hc,
                        "stops": stops,
                    }
                )
        return out

    def rid(self, key: tuple, on: date) -> str | None:
        """The live feed's id for the train of one part of a journey on a day."""
        i, back = key
        row = self.con.execute("SELECT uid FROM services WHERE id = ?", (i,)).fetchone()
        return row and _rid(row[0], on - timedelta(days=back))

    def _calls(self, crs: str, on: date) -> list[tuple]:
        if (crs, on) not in self._kept:
            if len(self._kept) > 400:
                self._kept.clear()
            self._kept[crs, on] = self._read_calls(crs, on)
        return self._kept[crs, on]

    def _read_calls(self, crs: str, on: date) -> list[tuple]:
        """(id, seq, arr, dep, plat, toc, bus, headcode) for the services that call there on the day, in
        minutes from its midnight. A train that set off the day before counts too."""
        out = []
        for back in (0, 1):
            d = on - timedelta(days=back)
            key, wd = f"{d:%y%m%d}", d.weekday() + 1
            rows = self.con.execute(
                "SELECT s.id, c.seq, c.arr, c.dep, c.plat, s.toc, s.bus, s.hc FROM calls c JOIN services s ON s.id = c.id "
                "WHERE c.crs = ? AND s.stp != 'C' AND s.lo <= ? AND s.hi >= ? AND substr(s.days, ?, 1) = '1' "
                "AND NOT EXISTS (SELECT 1 FROM services x WHERE x.uid = s.uid AND x.stp < s.stp "
                "AND x.lo <= ? AND x.hi >= ? AND substr(x.days, ?, 1) = '1')",
                (crs, key, key, wd, key, key, wd),
            )
            for i, seq, arr, dep, *rest in rows:
                if back and max(arr or 0, dep or 0) < DAY:
                    continue
                move = back * DAY
                out.append(((i, back), seq, None if arr is None else arr - move, None if dep is None else dep - move, *rest))  # fmt: skip
        return out

    def _path(self, key: tuple) -> list[tuple]:
        i, back = key
        return [
            (crs, seq, arr and arr - back * DAY, dep and dep - back * DAY, plat)
            for crs, seq, arr, dep, plat in self.con.execute(
                "SELECT crs, seq, arr, dep, plat FROM calls WHERE id = ? ORDER BY seq", (i,)
            )
        ]

    def _through(self, found: list[dict], o: str, d: str, way: str | None) -> list[dict]:
        if not way:
            return found
        want, crs = way.split("-")
        at: dict[tuple, bool] = {}

        def calls(x: dict) -> bool:
            if x["how"]:
                return crs in (x["from"], x["to"])
            part = (x["key"], x["from"], x["dep"], x["to"], x["arr"])
            if part not in at:
                at[part] = any(c["ridden"] and c["crs"] == crs for c in self.stops(x))
            return at[part]

        return [j for j in found if any(calls(x) for x in j["legs"]) == (want == "via")]

    def stops(self, x: dict) -> list[dict]:
        """Every stop of the train of one part of a journey, and which of them are ridden."""
        path = self._path(x["key"])
        i = next(k for k, c in enumerate(path) if c[0] == x["from"] and c[3] == x["dep"])
        j = next(k for k, c in enumerate(path) if k > i and c[0] == x["to"] and c[2] == x["arr"])
        return [{"crs": c[0], "arr": c[2], "dep": c[3], "plat": c[4], "ridden": i <= k <= j}
                for k, c in enumerate(path)]  # fmt: skip

    def _walks(self, crs: str, on: date) -> list[tuple]:
        """(other station, minutes, how, first, last) for the ways out of a station that day."""
        rows = self.con.execute(
            "SELECT b, minutes, how, lo, hi, days FROM links WHERE a = ?", (crs,)
        )
        return [r[:5] for r in rows if r[5][on.weekday()] == "1"]

    def plan(self, o: str, d: str, on: date, lo: int, hi: int, needed, way: str | None = None) -> list[dict]:  # fmt: skip
        """Journeys leaving between `lo` and `hi`. `needed(station, toc, toc)` is the time a change
        takes, or None where it isn't known, and then no change is offered there. `way` keeps to
        journeys through a station ("via-RUG") or away from it ("avoid-RUG")."""

        def leg(x, a, z, dep, arr, pa, pz) -> dict:
            return {"from": a, "to": z, "dep": dep, "arr": arr, "plat": pa, "to_plat": pz, "toc": x[5], "bus": bool(x[6]), "how": None, "hc": x[7], "key": x[0]}  # fmt: skip

        def on_foot(a, z, dep, w) -> dict:
            return {"from": a, "to": z, "dep": dep, "arr": dep + w[1], "plat": None, "to_plat": None, "toc": None, "bus": False, "how": w[2], "hc": None, "key": None}  # fmt: skip

        spare = lambda crs: needed(crs, "", "")  # noqa: E731  # to get in or out of a station
        open_at = lambda w, m: w[3] <= m % DAY <= w[4]  # noqa: E731
        leave = [x for x in self._calls(o, on) if x[3] is not None and lo <= x[3] <= hi]
        reach = {x[0]: x for x in self._calls(d, on) if x[2] is not None}
        found, later = [], []
        for x in leave:
            z = reach.get(x[0])
            if z and z[1] > x[1]:
                found.append({"dep": x[3], "arr": z[2], "legs": [leg(x, o, d, x[3], z[2], x[4], z[4])]})  # fmt: skip
            else:
                later.append(x)
        # a train to a station near `d`, and a walk
        for w in self._walks(d, on):
            extra = spare(w[0])
            if extra is None or w[0] == o:
                continue
            near = {x[0]: x for x in self._calls(w[0], on) if x[2] is not None}
            for x in leave:
                z = near.get(x[0])
                if z and z[1] > x[1] and open_at(w, z[2] + int(extra)):
                    foot = on_foot(w[0], d, z[2] + int(extra), w)
                    found.append({"dep": x[3], "arr": foot["arr"], "legs": [leg(x, o, w[0], x[3], z[2], x[4], z[4]), foot]})  # fmt: skip
        # a walk to a station near `o`, and a train
        for w in self._walks(o, on):
            extra = spare(w[0])
            if extra is None or w[0] == d:
                continue
            for x in self._calls(w[0], on):
                z = reach.get(x[0])
                if x[3] is None or not z or z[1] <= x[1]:
                    continue
                go = x[3] - int(extra) - w[1]
                if lo <= go <= hi and open_at(w, go):
                    found.append({"dep": go, "arr": z[2], "legs": [on_foot(o, w[0], go, w), leg(x, w[0], d, x[3], z[2], x[4], z[4])]})  # fmt: skip
        # where the trains into `d` can be joined
        joins: dict[str, list] = defaultdict(list)
        for key, z in reach.items():
            if not lo <= z[2] <= hi + 8 * 60:
                continue
            for crs, seq, _, dep, plat in self._path(key):
                if seq < z[1] and dep is not None and crs != o:
                    joins[crs].append((dep, z[2], plat, z))
        for v in joins.values():
            v.sort(key=lambda j: j[:2])
        ways: dict[tuple, list] = {}  # station got off at: (station got on at, the way there)

        def board_at(crs, arr, toc, where: dict, name: str):
            """(station, way there, the first minute to board, rows from then) after getting off."""
            if (name, crs) not in ways:
                got = [(crs, None)] if crs in where else []
                got += [(w[0], w) for w in self._walks(crs, on) if w[0] in where]
                ways[name, crs] = got
            for start, w in ways[name, crs]:
                ready, foot = arr, None
                if w:
                    off, up = spare(crs), spare(start)
                    if off is None or up is None or not open_at(w, arr + int(off)):
                        continue
                    foot = on_foot(crs, start, arr + int(off), w)
                    ready = foot["arr"] + int(up)
                rows = where[start]
                for row in rows[bisect_left(rows, ready, key=lambda j: j[0]) :]:
                    if row[0] - ready > MAX_WAIT:
                        break
                    if not w:
                        need = needed(crs, toc, row[3][5])
                        if need is None or row[0] - arr < need:
                            continue
                    yield start, foot, ready, row

        def onward(crs, arr, x):
            """The best last train after getting off `x`: (rank, legs)."""
            best = None
            for start, foot, ready, (dep, end, plat, z) in board_at(crs, arr, x[5], joins, "last"):
                # the earliest finish, then no walk, and then the longest time to change
                rank = (end, bool(foot), ready - dep)
                if z[0] != x[0] and (best is None or rank < best[0]):
                    best = (rank, [y for y in (foot, leg(z, start, d, dep, end, plat, z[4])) if y])
            return best

        for x in later:
            best = None
            for crs, seq, arr, _, plat in self._path(x[0]):
                if seq > x[1] and arr is not None and crs != d and (then := onward(crs, arr, x)):
                    if best is None or then[0] < best[0]:
                        best = (then[0], [leg(x, o, crs, x[3], arr, x[4], plat), *then[1]])
            if best:
                found.append({"dep": x[3], "arr": best[0][0], "legs": best[1]})

        # two changes, at the 250 busiest stations: which trains end at a place a last train leaves
        ends: dict[tuple, list] = defaultdict(list)
        near = {w[0] for b in joins if b in self.hubs for w in self._walks(b, on)}
        for crs in (self.hubs & (set(joins) | near)) - {o, d}:
            for y in self._calls(crs, on):
                if y[2] is not None and lo <= y[2] <= hi + 8 * 60:
                    ends[y[0]].append((crs, y))
        middle: dict[str, list] = {}

        def through(crs) -> list:
            """(leaves, reaches `d`, platform, train, legs after it) for the trains from a station."""
            rows = []
            for y in self._calls(crs, on):
                if y[3] is None or not lo <= y[3] <= hi + 8 * 60 or y[0] in reach:
                    continue
                best = None
                for b, end in ends.get(y[0], ()):
                    if end[1] > y[1] and b != crs and (then := onward(b, end[2], y)):
                        if best is None or then[0] < best[0]:
                            best = (then[0], [leg(y, crs, b, y[3], end[2], y[4], end[4]), *then[1]])
                if best:
                    rows.append((y[3], best[0][0], y[4], y, best[1]))
            return sorted(rows, key=lambda r: r[:2])

        class Middle(dict):
            def __contains__(_, crs) -> bool:  # noqa: N805
                return crs in self.hubs and crs not in (o, d)

            def __missing__(_, crs) -> list:  # noqa: N805
                middle[crs] = middle.get(crs) or through(crs)
                return middle[crs]

        mids = Middle()
        for x in later:
            best = None
            for crs, seq, arr, _, plat in self._path(x[0]):
                if seq <= x[1] or arr is None or crs not in self.hubs or crs == d:
                    continue
                for _, foot, ready, row in board_at(crs, arr, x[5], mids, "middle"):
                    rank = (row[1], bool(foot), ready - row[0])
                    if row[3][0] != x[0] and (best is None or rank < best[0]):
                        first = leg(x, o, crs, x[3], arr, x[4], plat)
                        best = (rank, [y for y in (first, foot, *row[4]) if y])
            if best:
                found.append({"dep": x[3], "arr": best[0][0], "legs": best[1]})
        return tidy(self._through(found, o, d, way))


def tidy(found: list[dict]) -> list[dict]:
    """The journeys worth showing, in order. One with a change goes when another that is no more
    trouble leaves as late and gets in as early, and a second change has to save time."""
    trains = lambda j: sum(not x["how"] for x in j["legs"])  # noqa: E731
    trouble = lambda j: (trains(j), len(j["legs"]))  # noqa: E731

    def beats(k: dict, j: dict) -> bool:
        if trouble(k) < trouble(j):
            give = WORTH_IT if trains(j) > 2 and trains(k) < trains(j) else 0
            return k["dep"] >= j["dep"] - give and k["arr"] <= j["arr"] + give
        better = (k["dep"], -k["arr"]) > (j["dep"], -j["arr"])
        return trouble(k) == trouble(j) and k["dep"] >= j["dep"] and k["arr"] <= j["arr"] and better

    out, seen = [], set()
    for j in sorted(found, key=lambda j: (j["dep"], j["arr"], trouble(j))):
        direct = len(j["legs"]) == 1
        if direct or not any(k is not j and beats(k, j) for k in found):
            # one change journey a departure and finish is enough
            if direct or (j["dep"], j["arr"]) not in seen:
                seen.add((j["dep"], j["arr"]))
                out.append(j)
    for j in out:
        j["overtaken"] = any(k["dep"] > j["dep"] and k["arr"] < j["arr"] for k in out)
    return out


def clock(on: date, minute: int) -> str:
    """UK local time as the pages read it, with its offset."""
    from rail_risk.passenger.clock import LONDON

    day = on + timedelta(days=minute // DAY)
    return (
        datetime(day.year, day.month, day.day, minute % DAY // 60, minute % 60)
        .replace(tzinfo=LONDON)
        .isoformat()
    )


if __name__ == "__main__":
    print(build(Path(sys.argv[1])))

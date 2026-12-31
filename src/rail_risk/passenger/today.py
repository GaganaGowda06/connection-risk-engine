# ruff: noqa: E501
"""What a passenger needs on the day besides times: messages about lines and stations, how full a
train is, where it is on the map, and journeys of today with any number of changes.

All but the last come from the live feed. A board of recorded days has none of the messages, and
then every answer here is empty.
"""

import re
import sqlite3
from datetime import datetime
from functools import lru_cache
from pathlib import Path

import duckdb
from fastapi import FastAPI, HTTPException, Query
from fastapi import Path as InPath

from rail_risk.passenger import pages as G
from rail_risk.passenger.board import STATION_REF
from rail_risk.passenger.clock import LONDON

LINE = ("Train", "Connections", "System", "PriorTrains")
OUT_OF_DATE_S = {"Train": 86400, "Connections": 86400}  # one that was never taken back
STATION_KEEP_S = 7 * 86400
SOURCE = re.compile(
    r"\s*(Latest information|More details|More information|Further information)[^.]*National Rail[^.]*\.?\s*$",
    re.I,
)
RID = r"^[0-9]{8}[0-9A-Za-z]{5,9}$"
MATCH_S = 20 * 60  # a train the feed has retimed by more than this isn't the planned one
MORE_WAYS = 6


def _rows(A, sql: str, args: tuple = ()) -> list[dict]:
    try:
        return A.board()._all(sql, args)
    except sqlite3.OperationalError:  # a recorded board, or one from before these were kept
        return []


# ---- messages


def notes(A, now: int) -> list[dict]:
    """Every message in force, the most serious and the newest first."""
    if A.board().con.execute("SELECT 1 FROM meta WHERE k = 'since'").fetchone() is None:
        return []
    out = []
    for r in _rows(A, "SELECT * FROM notes WHERE t <= ? ORDER BY sev DESC, t DESC", (now,)):
        if now - r["t"] > OUT_OF_DATE_S.get(r["cat"], STATION_KEEP_S):
            continue
        low = r["body"].lower()
        kind = "line" if r["cat"] in LINE else "station"
        if kind == "station" and re.search(r"\blifts?\b|escalator|step.free", low):
            kind = "lift"
        text = SOURCE.sub("", r["body"]).strip()
        if text:
            out.append({"id": r["id"], "kind": kind, "text": text, "url": r["url"], "severe": r["sev"] >= 2,
                        "said": A.iso(int(r["t"])), "stations": r["places"].split()})  # fmt: skip
    return out


def notes_for(A, now: int, stops: list[str], ends: tuple = ()) -> list[dict]:
    """Messages for a journey: about a line, when two or more of its stops are named, and about a
    station, when it is one the passenger uses."""
    want, ends = set(stops), {x for x in ends if x}
    out = []
    for n in notes(A, now):
        named = want & set(n["stations"])
        if len(named) >= 2 if n["kind"] == "line" else bool(ends & set(n["stations"])):
            out.append(_named(A, n, ends if n["kind"] != "line" else ()))
    return out


def _named(A, n: dict, first=()) -> dict:
    """The message without its long list of stations, only the ones that matter here."""
    at = [A.board().station_name(c) for c in n["stations"] if c in first]
    return {**{k: v for k, v in n.items() if k != "stations"}, "at": [x for x in at if x]}


# ---- how full it is


def coaches(A, rid: str, now: int) -> dict | None:
    """The newest report of how full a train is, for each coach when the company gives that."""
    rows = _rows(A, "SELECT * FROM loads WHERE rid = ? AND t <= ? ORDER BY t DESC, tpl", (rid, now))
    if not rows:
        return None
    t, tpl = rows[0]["t"], rows[0]["tpl"]
    got = [r for r in rows if r["t"] == t and r["tpl"] == tpl]
    parts = [r for r in got if r["coach"]]
    whole = next((r["pct"] for r in got if not r["coach"]), None)
    if not parts and whole is None:
        return None
    kinds = {r["coach"]: r for r in _rows(A, "SELECT * FROM cars WHERE rid = ?", (rid,))}
    train = A.known_train(rid, now)
    at = next((c["name"] for c in (train or {}).get("calls", []) if c["tpl"] == tpl), None)
    parts.sort(key=lambda r: (not r["coach"].isdigit(), int(r["coach"]) if r["coach"].isdigit() else 0, r["coach"]))  # fmt: skip
    one = lambda r: kinds.get(r["coach"]) or {}  # noqa: E731
    shown = [{"coach": r["coach"], "full": r["pct"], "first": one(r).get("cls") == "First",
              "toilet": bool(one(r).get("toilet"))} for r in parts]  # fmt: skip
    standard = [x for x in shown if not x["first"]]
    least = min(standard, key=lambda x: x["full"]) if len(standard) > 1 else None
    if whole is None:
        whole = round(sum(x["full"] for x in shown) / len(shown))
    return {"at": at, "said": A.iso(int(t)), "full": whole, "coaches": shown, "quietest": least and least["coach"]}  # fmt: skip


def fullness(A, rids: list[str], now: int) -> dict[str, int]:
    """One figure a train, for a list."""
    marks = ",".join("?" * len(rids))
    rows = _rows(A, f"SELECT rid, tpl, coach, pct, t FROM loads WHERE rid IN ({marks}) AND t <= ? ORDER BY t", (*rids, now))  # noqa: S608  # fmt: skip
    last: dict[str, tuple] = {r["rid"]: (r["t"], r["tpl"]) for r in rows}
    out = {}
    for rid, key in last.items():
        got = [r for r in rows if r["rid"] == rid and (r["t"], r["tpl"]) == key]
        whole = [r["pct"] for r in got if not r["coach"]] or [r["pct"] for r in got]
        out[rid] = round(sum(whole) / len(whole))
    return out


# ---- on the map


@lru_cache(maxsize=1)
def _crs_of(ref: Path = STATION_REF) -> dict[str, str]:
    if not ref.exists():
        return {}
    return dict(duckdb.sql(f"SELECT tiploc, any_value(crs) FROM '{ref}' WHERE crs IS NOT NULL GROUP BY tiploc").fetchall())  # noqa: S608  # fmt: skip


@lru_cache(maxsize=1)
def _spots() -> dict[str, tuple[float, float]]:
    return {p["crsCode"]: (round(p["lat"], 4), round(p["long"], 4)) for p in G._places(G.PLACES)}


def _when(A, c: dict, ev: str) -> int:
    """The time of a stop, the side asked for if it has one."""
    return A.best(c, ev if c[ev] is not None else "arr" if ev == "dep" else "dep")


def where(A, t: dict, now: int) -> dict | None:
    """Its line on the map and where it is: from its last report, and between two reports by how
    far through that part it should be. None when we have no place for its stops."""
    spots = _spots()
    calls = [c for c in t["calls"] if c["crs"] in spots and not c["cancelled"]]
    if len(calls) < 2:
        return None
    seen: list[dict] = []
    more = {tpl: crs for tpl, crs, _ in t_.places()} if (t_ := A.timetable()) else {}
    for r in _rows(A, "SELECT tpl, event AS ev, actual FROM reports WHERE rid = ? AND t <= ? ORDER BY actual, rowid", (t["rid"], now)):  # fmt: skip
        crs = _crs_of().get(r["tpl"]) or more.get(r["tpl"])
        if crs in spots:
            if seen and seen[-1]["crs"] == crs:
                seen[-1] |= {"ev": r["ev"], "at": r["actual"]}
            else:
                seen.append({"crs": crs, "ev": r["ev"], "at": r["actual"]})
    name = A.board().station_name
    # by its own reports and not by station: a train round a loop calls at one place twice
    done = max(
        (
            i
            for i, c in enumerate(calls)
            if c["arr_actual"] is not None or c["dep_actual"] is not None
        ),
        default=-1,
    )
    track = [x["crs"] for x in seen] + [c["crs"] for c in calls[done + 1 :]]
    if not seen:
        track, at, words, state = [c["crs"] for c in calls], spots[calls[0]["crs"]], f"Hasn't left {name(calls[0]['crs'])} yet", "waiting"  # fmt: skip
        if now - _when(A, calls[0], "dep") > 120:
            words, state = "No report of where it is yet", "unknown"
    else:
        # stops made before our first report of it are still part of the way
        heard = next((i for i, c in enumerate(calls) if c["crs"] == seen[0]["crs"]), None)
        first = heard if heard is not None else next((i for i, c in enumerate(calls) if _when(A, c, "dep") > seen[0]["at"]), 0)  # fmt: skip
        track = [c["crs"] for c in calls[:first]] + track
        last = seen[-1]
        here, ahead = spots[last["crs"]], calls[done + 1 :]
        clock = A.iso(last["at"])[11:16]
        if not ahead:
            at, words, state = here, f"Arrived at {name(last['crs'])} at {clock}", "arrived"
        elif last["ev"] == "arr":
            at, words, state = here, f"At {name(last['crs'])} since {clock}", "stopped"
        else:
            goal = ahead[0]
            due = _when(A, goal, "arr")
            part = min(0.95, max(0.0, (now - last["at"]) / max(1, due - last["at"])))
            there = spots[goal["crs"]]
            at = tuple(round(a + (b - a) * part, 4) for a, b in zip(here, there, strict=True))
            did = "Left" if last["ev"] == "dep" else "Passed"
            words, state = f"{did} {name(last['crs'])} at {clock}, next stop {name(goal['crs'])}", "moving"  # fmt: skip
    return {
        "track": [spots[c] for c in track], "at": at, "state": state, "words": words,
        "stops": [{"crs": c["crs"], "name": c["name"], "place": spots[c["crs"]], "done": i <= done,
                   "time": A.iso(_when(A, c, "dep"))} for i, c in enumerate(calls)],
    }  # fmt: skip


# ---- today with more changes


def more_ways(A, o: str, d: str, lo: int, hi: int, now: int, way: str | None = None) -> list[dict]:  # fmt: skip
    """Journeys with a change that the timetable finds, on any line and across London, checked
    against the live times: one with a cancelled train, or a change that no longer works, goes.
    With `way`, only those through a station or away from it, and direct trains count too."""
    t = A.timetable()
    if t is None:
        return []
    on = datetime.fromtimestamp(lo, LONDON).date()
    if not t.covers(on):
        return []
    zero = int(datetime(on.year, on.month, on.day, tzinfo=LONDON).timestamp())
    out = []
    for j in A.plan_day(o, d, on, way):
        if (len(j["legs"]) < 2 and not way) or not lo - 3600 <= zero + j["dep"] * 60 <= hi or any(x["bus"] for x in j["legs"]):  # fmt: skip
            continue
        got = _live(A, t, j, on, zero, now)
        if got and lo <= got["start"] <= hi:
            out.append(got)
    out.sort(key=lambda x: (x["end"], -x["start"]))
    best: list[dict] = []
    for x in out:  # one that leaves no later than another that is in no later is no use
        if not any(y["start"] >= x["start"] for y in best):
            best.append(x)
    best = sorted(best[:MORE_WAYS], key=lambda x: x["start"])
    return [x["show"] for x in best]


def _live(A, t, j: dict, on, zero: int, now: int) -> dict | None:
    """A planned journey with today's times, or None when it no longer works."""
    shown = A.show_plan(on, j)
    ready, was = None, None  # when the passenger can board, and the leg before
    start = end = None
    tight = None
    for x, leg in zip(j["legs"], shown["legs"], strict=True):
        if x["how"]:
            begin = zero + x["dep"] * 60 if ready is None else ready
            if was and not was["how"]:
                begin += int(A.minutes_needed(x["from"], was["toc"], was["toc"]) or 0) * 60
            finish = begin + (x["arr"] - x["dep"]) * 60
        else:
            rid = t.rid(x["key"], on)
            train = rid and A.known_train(rid, now)
            if not train:
                return None
            dep, arr = zero + x["dep"] * 60, zero + x["arr"] * 60
            a = next((c for c in train["calls"] if c["crs"] == x["from"] and c["dep"] and abs(c["dep"] - dep) <= MATCH_S), None)  # fmt: skip
            z = a and next((c for c in train["calls"] if c["crs"] == x["to"] and c["arr"] and c["seq"] > a["seq"] and abs(c["arr"] - arr) <= MATCH_S), None)  # fmt: skip
            if not z or a["cancelled"] or z["cancelled"] or a["dep_actual"] is not None:
                return None
            begin, finish = A.best(a, "dep"), A.best(z, "arr")
            if ready is not None:
                need = 0 if was["how"] else (A.minutes_needed(x["from"], was["toc"], x["toc"]) or 0)
                if begin - ready < need * 60:
                    return None
                spare = (begin - ready) // 60 - int(need)
                tight = spare if tight is None else min(tight, spare)
            elif begin < now:
                return None
            leg |= {"rid": rid, "platform": a["dep_plat"], "timetable_only": bool(a.get("filled"))}
        leg |= {"departure": A.iso(begin), "arrival": A.iso(finish)}
        start, end = start if start is not None else begin, finish
        ready, was = finish, x
    shown |= {"departure": A.iso(start), "arrival": A.iso(end), "minutes": (end - start) // 60,
              "spare_min": tight, "overtaken": False}  # fmt: skip
    return {"start": start, "end": end, "show": shown}


def add(app: FastAPI, A) -> None:
    @app.get("/api/disruption")
    def disruption(station: str | None = Query(None, pattern=G.CRS)) -> dict:
        """Messages in force, for one station or about lines anywhere."""
        now = A.clock().now()
        if station:
            crs, _ = A.stations_asked(station, None)
            got = [_named(A, n) for n in notes(A, now) if crs in n["stations"]]
        else:
            got = [_named(A, n) for n in notes(A, now) if n["kind"] == "line"]
        return {"notes": got, "freshness": A.freshness(now)}

    @app.get("/api/where/{rid}")
    def whereabouts(rid: str = InPath(pattern=RID)) -> dict:
        now = A.clock().now()
        t = A.known_train(rid, now)
        if t is None:
            raise HTTPException(404, "We don't know that train.")
        if all(c["cancelled"] for c in t["calls"]):
            raise HTTPException(404, "This train is cancelled, so it isn't on the map.")
        got = where(A, t, now)
        if got is None:
            raise HTTPException(404, "We can't place this train's stations on a map.")
        first, end = t["calls"][0], t["calls"][-1]
        return {"rid": rid, "title": f"{A.iso(first['dep'] or first['arr'])[11:16]} {first['name']} to {end['name']}",
                "operator": A.operator(t["toc"]), **got, "freshness": A.freshness(now)}  # fmt: skip

    @app.get("/api/more-ways")
    def ways(
        origin: str = Query(alias="from", pattern=G.CRS),
        dest: str = Query(alias="to", pattern=G.CRS),
        at: str | None = Query(None, pattern=G.WHEN),
        window_min: int = Query(120, ge=10, le=240),
        way: str | None = Query(None, pattern=A.WAY),
    ) -> dict:
        """Today's journeys with any changes, for places that few trains join."""
        now = A.clock().now()
        o, d = A.stations_asked(origin, dest)
        lo, hi, _ = A.window(at, window_min, now)
        way = A.way_asked(way, o, d)
        said = way and {
            "kind": way.split("-")[0],
            "crs": way[-3:],
            "name": A.board().station_name(way[-3:]),
        }
        return {
            "way": said,
            "journeys": more_ways(A, o, d, lo, hi, now, way),
            "freshness": A.freshness(now),
        }


__all__ = ["add", "coaches", "fullness", "more_ways", "notes", "notes_for", "where"]

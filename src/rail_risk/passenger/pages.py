# ruff: noqa: E501
"""What the app's own pages ask for: station boards, a train's record, how a route usually runs,
the last way home, trouble across the network and where the stations are.

`add` puts them on the passenger API and is given that module, so there is one clock and one board.
Everything about today is cut at the clock's `now`, and past days come from before today.
"""

import json
import os
import threading
from collections import Counter
from datetime import datetime
from functools import lru_cache
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query

from rail_risk.ingest.mct import MctError
from rail_risk.passenger import history as R
from rail_risk.passenger.past import day_kind

HISTORY = Path(os.environ.get("RAIL_HISTORY", R.HISTORY))
PLACES = Path(os.environ.get("RAIL_PLACES", "data/interim/ref/stations.json"))
CRS = r"^[A-Za-z]{3}$"
WHEN = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$"
AROUND_S = 3600  # the network page looks this far each side of now
HOUR = 3600
SLIPPED_S = 180  # a train this late is worth giving a reason for
SURE_ENOUGH = 0.8  # the last way home has to work this often
NIGHT_ENDS = 4  # the last trains of a day run until 4 in the morning
_lock = threading.Lock()
_network: dict = {}


def change_time(A, crs: str) -> float | None:
    """Only shown on the station page, so a site without the file leaves it out. Changes and claims
    are worked out from it and still stop."""
    try:
        return A.official_minutes(crs, "", "")
    except MctError:
        return None


def history(A) -> R.History | None:
    try:
        made = HISTORY.stat().st_mtime_ns
    except FileNotFoundError:
        return None
    # each night's file takes the old one's place, so an open one has to be let go
    if getattr(A._local, "history_of", None) != (HISTORY, made):
        A._local.history, A._local.history_of = R.History(HISTORY), (HISTORY, made)
    return A._local.history


def past_days(A, leg: dict, arrival: str, on) -> tuple[list[tuple], str | None]:
    """How a timetabled train did where it is left, on earlier days of the same kind, and the time
    it is usually due there. On a day of changed times it runs a few minutes from its usual ones."""
    h = history(A)
    usual = h and h.usual_time(leg["to"], arrival[11:16], leg["toc"], leg["hc"])
    return (
        (h.past(leg["to"], usual, leg["toc"], leg["hc"], str(on)), usual) if usual else ([], None)
    )


def record(A, t: dict, call: dict, strip: bool = False) -> dict | None:
    """How this train did at this stop on earlier days of the same kind."""
    h = history(A)
    if h is None or call["arr"] is None or not t["headcode"]:
        return None
    day = f"{t['rid'][:4]}-{t['rid'][4:6]}-{t['rid'][6:8]}"
    past = h.past(call["crs"], A.iso(call["arr"])[11:16], t["toc"], t["headcode"], day)
    return R.summary(past, day_kind(day), strip)


def why(t: dict) -> dict | None:
    """The reason the train company gave, for a train that is cancelled or running late now. Its
    text is null when the code is one we have no wording for."""
    gone = any(c["cancelled"] for c in t["calls"])
    code = t["cancel_reason"] if gone else t.get("late_reason") if _late_now(t) else None
    if not code:
        return None
    return {"text": R.words(code), "crew": R.is_crew(code), "for": "cancelled" if gone else "late"}


def _late_now(t: dict) -> bool:
    """By the next time it is expected, or the last one it reported once it has finished."""
    ends = [(c, ev) for c in t["calls"] for ev in ("arr", "dep") if c[ev] is not None]
    ahead = [(c, ev) for c, ev in ends if c[f"{ev}_actual"] is None and c[f"{ev}_est"] is not None]
    if any(c[f"{ev}_delayed"] and c[f"{ev}_actual"] is None for c, ev in ends):
        return True
    if ahead:
        c, ev = ahead[0]
        return c[f"{ev}_est"] - c[ev] >= SLIPPED_S
    done = [(c, ev) for c, ev in ends if c[f"{ev}_actual"] is not None]
    return (
        bool(done) and done[-1][0][f"{done[-1][1]}_actual"] - done[-1][0][done[-1][1]] >= SLIPPED_S
    )


@lru_cache(maxsize=1)
def _places(path: Path) -> list[dict]:
    return json.loads(path.read_text()) if path.exists() else []


def _trouble(A, now: int) -> dict:
    """Trains due to call somewhere within an hour of now: how many are cancelled or late, by
    company, and the reasons given."""
    lo, hi = now - AROUND_S, now + AROUND_S
    rows = A.board()._all(
        """
        WITH r AS (SELECT DISTINCT rid FROM visits WHERE dep BETWEEN ? AND ? AND seen <= ?),
        v AS (SELECT r.rid, (SELECT max(seen) FROM trains t WHERE t.rid = r.rid AND t.seen <= ?) AS s FROM r)
        SELECT v.rid, t.toc, t.deleted, t.cancel_reason,
          (SELECT max(cancelled) FROM calls c WHERE c.rid = v.rid AND c.seen =
             (SELECT max(seen) FROM calls x WHERE x.rid = v.rid AND x.seen <= ?)) AS gone,
          (SELECT coalesce(actual, est) - CASE event WHEN 'arr' THEN arr ELSE dep END FROM events e
             WHERE e.rid = v.rid AND e.t <= ? AND coalesce(actual, est) IS NOT NULL
             ORDER BY e.t DESC, e.rowid LIMIT 1) AS late,
          (SELECT reason FROM whys w WHERE w.rid = v.rid AND w.t <= ? ORDER BY w.t DESC LIMIT 1) AS why
        FROM v JOIN trains t ON t.rid = v.rid AND t.seen = v.s""",
        (lo, hi, now, now, now, now, now),
    )
    by: dict[str, Counter] = {}
    causes: Counter = Counter()
    crew = 0
    for r in rows:
        if r["deleted"]:
            continue
        c = by.setdefault(r["toc"], Counter())
        c["trains"] += 1
        late = (r["late"] or 0) / 60
        if r["gone"]:
            c["cancelled"] += 1
        elif late >= R.ON_TIME_MIN:
            c["late"] += 1
            c["very_late"] += late >= R.VERY_LATE_MIN
        code = r["cancel_reason"] if r["gone"] else r["why"] if late >= R.ON_TIME_MIN else None
        crew += R.is_crew(code)
        if code in R.reasons()["reasons"]:
            causes[R.words(code)] += 1
    keys = ("trains", "cancelled", "late", "very_late")
    companies = [{"operator": A.operator(k), "code": k, **{x: v[x] for x in keys}} for k, v in by.items()]  # fmt: skip
    companies.sort(key=lambda x: (-(x["cancelled"] + x["late"]) / x["trains"], x["operator"]))
    return {
        **{x: sum(v[x] for v in by.values()) for x in keys},
        "for_crew": crew,
        "companies": companies,
        "reasons": [{"text": t, "n": n} for t, n in causes.most_common(8)],
    }


def add(app: FastAPI, A) -> None:
    @app.get("/api/board")
    def station_board(
        at_station: str = Query(alias="station", pattern=CRS),
        kind: str = Query("dep", pattern="^(dep|arr)$"),
        at: str | None = Query(None, pattern=WHEN),
        limit: int = Query(25, ge=1, le=40),
    ) -> dict:
        """Departures or arrivals at one station, like the screen on the wall."""
        now, b = A.clock().now(), A.board()
        crs, _ = A.stations_asked(at_station, None)
        lo, hi, _ = A.window(at, 120, now)
        early = lo if at else lo - A.LOOK_BACK_S
        out = []
        for rid in b.candidates(crs, kind, early, hi, now, waiting=kind == "dep" and not at):
            t = A.known_train(rid, now)
            c = t and next((c for c in t["calls"] if c["crs"] == crs and c[kind] is not None and early <= c[kind] <= hi), None)  # fmt: skip
            if not c:
                continue
            if not at:
                if kind == "dep" and not A.catchable(c, lo, now):
                    continue
                # an arrival stays up for five minutes after it is in
                if kind == "arr" and max(A.best(c, "arr"), c["arr"]) < now - A.OVERDUE_S:
                    continue
            other = t["calls"][-1 if kind == "dep" else 0]
            if other is c:
                continue
            i = t["calls"].index(c)
            path = t["calls"][i + 1 :] if kind == "dep" else t["calls"][:i]
            out.append({
                "rid": rid, "operator": A.operator(t["toc"]), "number": t["headcode"], "stop": A.stop_state(c, kind),
                "other_end": {"crs": other["crs"], "name": other["name"] or other["tpl"]},
                "coaches": c["coaches"], "why": why(t),
                "via": [x["name"] for x in path if x["name"] and not x["cancelled"]],
            })  # fmt: skip
            if len(out) == limit:
                break
        return {"station": {"crs": crs, "name": b.station_name(crs), "change_min": change_time(A, crs)}, "kind": kind, "searched_from": A.iso(lo),
                "trains": out, "buses": A.buses_out(crs, None, lo, hi, now) if kind == "dep" else [],
                "freshness": A.freshness(now)}  # fmt: skip

    @app.get("/api/usual")
    def usual(
        origin: str = Query(alias="from", pattern=CRS), dest: str = Query(alias="to", pattern=CRS)
    ) -> dict:
        """How today's direct trains between two stations did on earlier days, hour by hour."""
        now = A.clock().now()
        o, d = A.stations_asked(origin, dest)
        h = history(A)
        day = A.iso(now)[:10]
        lo = A.uk_time(f"{day}T04:00")
        trains, hours, gone, all_past = [], {}, [], 0
        if h:
            for t in A.board().timetable(o, d, lo, lo + 23 * HOUR, now):
                past = h.past(d, A.iso(t["arr"])[11:16], t["toc"], t["headcode"], day)
                s = R.summary(past, day_kind(day))
                if s is None:
                    continue
                trains.append({"rid": t["rid"], "operator": A.operator(t["toc"]), "departure": A.iso(t["dep"]),
                               "arrival": A.iso(t["arr"]), "record": s})  # fmt: skip
                all_past += len(past)
                c = hours.setdefault(int(A.iso(t["dep"])[11:13]), Counter())
                for k in ("days", "on_time", "late", "very_late", "cancelled", "cancelled_for_crew"):  # fmt: skip
                    c[k] += s[k]
                gone += [w for _, late, w in past if late == R.GONE]
        ends = sorted((x["record"]["first_day"], x["record"]["last_day"]) for x in trains)
        return {
            "from": {"crs": o, "name": A.board().station_name(o)},
            "to": {"crs": d, "name": A.board().station_name(d)},
            "day_kind": day_kind(day),
            "first_day": ends[0][0] if ends else None,
            "last_day": max(e for _, e in ends) if ends else None,
            "journeys": all_past,
            # hours after midnight belong at the end of the day
            "hours": [{"hour": k, **hours[k]} for k in sorted(hours, key=lambda k: (k - 4) % 24)],
            "reasons": R.top_reasons(gone, 4),
            "trains": sorted(trains, key=lambda x: x["departure"]),
            "freshness": A.freshness(now),
        }

    @app.get("/api/last")
    def last(
        origin: str = Query(alias="from", pattern=CRS), dest: str = Query(alias="to", pattern=CRS)
    ) -> dict:
        """The last journeys of the day, and the last one with something behind it if it goes wrong."""
        now = A.clock().now()
        o, d = A.stations_asked(origin, dest)
        t = datetime.fromisoformat(A.iso(now))
        start = A.uk_time(f"{A.iso(now - NIGHT_ENDS * HOUR)[:10]}T{NIGHT_ENDS:02d}:00")
        end = start + 24 * HOUR
        found: dict[str, dict] = {}
        lo = end
        while lo > now and len(found) < 3:
            lo = max(lo - HOUR, now)
            try:
                got = A.options_for(o, d, now, A.iso(lo)[:16], 60, ahead=True)
            except HTTPException:
                continue  # the timetable for after midnight is not loaded
            for x in got:
                if x["cancelled"] or x["start"]["dep"] < now or x["start"]["dep"] >= end:
                    continue
                chance = x["chance"] if x["chance"] is not None else _chance(x)
                if x["kind"] == "direct" or (chance or 0) >= SURE_ENOUGH:
                    found[x["id"]] = x
        # a journey that leaves earlier and arrives later is never worth offering
        best: list[dict] = []
        for x in sorted(found.values(), key=lambda x: (-x["start"]["dep"], x["finish"]["arr"])):
            if not best or x["finish"]["arr"] < min(y["finish"]["arr"] for y in best):
                best.append(x)
        best = best[:4]
        return {
            "from": {"crs": o, "name": A.board().station_name(o)},
            "to": {"crs": d, "name": A.board().station_name(d)},
            "day": str(t.date()),
            "last": [A.option_out(x, None) for x in best],
            "freshness": A.freshness(now),
        }

    def _chance(x: dict) -> float | None:
        """How much of the trip has a known end, which for the last train is making the change."""
        return None if x["trip"] is None else x["trip"].by(x["finish"]["arr"] + HOUR)

    @app.get("/api/network")
    def network() -> dict:
        now = A.clock().now()
        at = now - now % 60
        with _lock:  # a slow question that everybody asks: work it out once a minute
            if _network.get("at") != (A.BOARD, at):
                _network.update(at=(A.BOARD, at), said=_trouble(A, at))
            said = _network["said"]
        return {**said, "freshness": A.freshness(now)}

    @app.get("/api/places")
    def places() -> dict:
        """Where the stations are. The nearest one is worked out on the phone, so nobody's
        position is ever sent here."""
        names = {s["crs"]: s["name"] for s in A.all_stations()}
        return {"places": [[p["crsCode"], names[p["crsCode"]], round(p["lat"], 4), round(p["long"], 4)]
                           for p in _places(PLACES) if p["crsCode"] in names]}  # fmt: skip

    return last

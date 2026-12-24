"""The passenger API: what the website calls.

It joins the train board (every station, minute by minute) with the frozen models' ledger. Both
are cut at the clock's `now`, so a replayed day behaves like a live one. Every time is returned as
UK local time with its offset. A number the models did not produce is never filled in: it is null
with the reason.
"""

import json
import os
import sqlite3
import threading
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Query
from fastapi import Path as UrlPath
from fastapi.staticfiles import StaticFiles

from rail_risk.config import load_routes
from rail_risk.ingest.mct import load_mct_table, mct_lookup
from rail_risk.passenger.board import Board
from rail_risk.passenger.clock import LONDON, Clock
from rail_risk.serving import artifacts as AR
from rail_risk.serving import provenance as PV
from rail_risk.serving.guard import Guard

BOARD = Path(os.environ.get("RAIL_BOARD", "data/interim/passenger/board.sqlite"))
LEDGER = Path(os.environ.get("RAIL_LEDGER", "data/interim/serve/state_demo/state.sqlite"))
GUARD = Path(os.environ.get("RAIL_GUARD", "reports/serving/guard_v2.json"))
CRS = r"^[A-Za-z]{3}$"
RID = r"^\d{15}$"
HUBS = ("BHM", "MAN", "BRI")
FIRST_HORIZON_MIN = 60
MAX_GAP_MIN = 60  # the longest change the model was trained on
STATIC = Path(__file__).parent / "static"
OPERATORS = {
    "AW": "Transport for Wales", "CC": "c2c", "CH": "Chiltern Railways", "CS": "Caledonian Sleeper",
    "EM": "East Midlands Railway", "ES": "Eurostar", "GC": "Grand Central", "GN": "Great Northern",
    "GR": "LNER", "GW": "Great Western Railway", "GX": "Gatwick Express", "HT": "Hull Trains",
    "HX": "Heathrow Express", "IL": "Island Line", "LD": "Lumo", "LE": "Greater Anglia",
    "LM": "West Midlands Trains", "LO": "London Overground", "ME": "Merseyrail", "NT": "Northern",
    "SE": "Southeastern", "SN": "Southern", "SR": "ScotRail", "SW": "South Western Railway",
    "TL": "Thameslink", "TP": "TransPennine Express", "VT": "Avanti West Coast",
    "XC": "CrossCountry", "XR": "Elizabeth line",
}  # fmt: skip

app = FastAPI(title="Passenger API", version="1.0")
_local = threading.local()


@app.middleware("http")
async def headers(request, call_next):
    """Answers change every minute, and the pages load nothing from anywhere else."""
    r = await call_next(request)
    r.headers["Cache-Control"] = "no-store" if request.url.path.startswith("/api/") else "no-cache"
    r.headers["X-Content-Type-Options"] = "nosniff"
    r.headers["Referrer-Policy"] = "no-referrer"
    if not request.url.path.startswith("/docs"):
        r.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'"
        )
    return r


@lru_cache(maxsize=1)
def clock() -> Clock:
    return Clock.from_env()


@lru_cache(maxsize=1)
def flag_minutes() -> float:
    return Guard.from_json(json.loads(GUARD.read_text())).flag_min if GUARD.exists() else 12.0


@lru_cache(maxsize=1)
def modelled_routes() -> frozenset[tuple[str, str]]:
    routes = load_routes("config/routes.yaml").routes
    return frozenset((r.origin, r.destination) for r in routes if not r.legacy)


@lru_cache(maxsize=1)
def mct_table():
    return load_mct_table()


@lru_cache(maxsize=4096)
def minutes_needed(hub: str, arr_toc: str, dep_toc: str) -> float | None:
    return mct_lookup(mct_table(), hub, arr_toc, dep_toc)


def operator(toc: str) -> str:
    return OPERATORS.get(toc, f"Operator {toc}")


def board() -> Board:
    b = getattr(_local, "board", None)
    if b is None:
        if not BOARD.exists():
            raise HTTPException(503, "The train board has not been built.")
        b = _local.board = Board(BOARD)
    return b


_trains: dict[tuple, dict | None] = {}
CACHE_S = 10
_MISSING: dict = {}


def known_train(rid: str, now: int) -> dict | None:
    """A train as known at the last whole 10 seconds, shared by every request in that time. It can
    be up to 10 seconds behind the clock and never ahead of it. Callers must not change it."""
    at = now - now % CACHE_S
    key = (BOARD, at, rid)
    hit = _trains.get(key, _MISSING)
    if hit is _MISSING:
        t = board().train(rid, at)
        if len(_trains) > 20_000:
            _trains.clear()
        _trains[key] = t
        return t
    return hit


def ledger() -> sqlite3.Connection:
    """The scored ledger, refused when other model runs wrote it."""
    con = getattr(_local, "ledger", None)
    if con is None:
        if not LEDGER.exists():
            raise HTTPException(503, "No predictions have been scored.")
        con = sqlite3.connect(f"file:{LEDGER}?mode=ro", uri=True, check_same_thread=False)
        con.row_factory = sqlite3.Row
        problems = PV.check(PV.read_meta(con), PV.mct_from_table())["run_problems"]
        if problems:
            con.close()
            raise HTTPException(503, "; ".join(problems))
        _local.ledger = con
    return con


def iso(epoch: int | None) -> str | None:
    return None if epoch is None else datetime.fromtimestamp(epoch, LONDON).isoformat()


def ledger_text(epoch: int) -> str:
    return datetime.fromtimestamp(epoch, UTC).strftime("%Y-%m-%d %H:%M:%S")


def ledger_epoch(text: str) -> int:
    return int(datetime.fromisoformat(text).replace(tzinfo=UTC).timestamp())


def uk_time(text: str) -> int:
    """UK local wall time to epoch. An hour that the spring clock change skips is refused."""
    try:
        t = datetime.fromisoformat(text).replace(tzinfo=LONDON)
    except ValueError as e:
        raise HTTPException(422, f"{text} is not a real date and time.") from e
    epoch = t.timestamp()
    if datetime.fromtimestamp(epoch, LONDON).replace(tzinfo=None) != t.replace(tzinfo=None):
        raise HTTPException(422, f"{text} does not exist: the clocks go forward.")
    return int(epoch)


def freshness(now: int) -> dict:
    last = board().last_message(now)
    age = None if last is None else round((now - last) / 60, 1)
    stale = age is None or age > flag_minutes()
    reason = "no train data yet" if age is None else f"no train data for {age:.0f} minutes"
    return {
        "mode": clock().mode,
        "label": clock().label(),
        "now": iso(now),
        "last_message": iso(last),
        "data_age_min": age,
        "stale": stale,
        "stale_reason": reason if stale else None,
    }


def stop_state(call: dict, ev: str) -> dict:
    """One side of a stop: planned, expected or actual, platform and a plain status."""
    plan, est, act = call[ev], call[f"{ev}_est"], call[f"{ev}_actual"]
    if call["cancelled"]:
        status, est = "cancelled", None
    elif act is not None:
        status = "arrived" if ev == "arr" else "departed"
    elif call[f"{ev}_delayed"] and est is None:
        status = "delayed_no_estimate"
    elif est is None:
        status = "scheduled"
    else:
        status = "expected"
    best = act if act is not None else est
    late = None if best is None or plan is None else round((best - plan) / 60)
    return {
        "planned": iso(plan),
        "expected": None if act is not None else iso(est),
        "actual": iso(act),
        "late_min": late,
        "status": status,
        "platform": call[f"{ev}_plat"],
    }


def public_train(t: dict) -> dict:
    calls = [
        {
            "crs": c["crs"],
            "name": c["name"] or c["tpl"],
            "arrival": stop_state(c, "arr") if c["arr"] is not None else None,
            "departure": stop_state(c, "dep") if c["dep"] is not None else None,
        }
        for c in t["calls"]
    ]
    gone = [bool(c["cancelled"]) for c in t["calls"]]
    return {
        "rid": t["rid"],
        "operator_code": t["toc"],
        "operator": operator(t["toc"]),
        "cancelled": all(gone),
        "part_cancelled": any(gone) and not all(gone),
        "calls": calls,
    }


def predictions(t: dict, now: int) -> dict:
    """The newest arrival forecast per modelled destination that was scored by `now`."""
    crs = [c["crs"] for c in t["calls"]]
    pairs = [(o, d) for i, o in enumerate(crs) for d in crs[i + 1 :] if (o, d) in modelled_routes()]
    if not pairs:
        return {"items": [], "why_none": "This route is not covered by the prediction model yet."}
    rows = (
        ledger()
        .execute(
            "SELECT * FROM arrival WHERE rid = ? AND snap_time <= ? ORDER BY snap_time",
            (t["rid"], ledger_text(now)),
        )
        .fetchall()
    )
    newest = {r["route"]: r for r in rows}
    by_dest: dict[str, dict] = {}
    for r in newest.values():
        dest = r["route"].split("-")[1].upper()
        call = next((c for c in reversed(t["calls"]) if c["crs"] == dest), None)
        if call is None or call["cancelled"] or call["arr_actual"] is not None:
            continue
        plan = ledger_epoch(r["pt_arr"])
        item = {
            "destination": dest,
            "likely": iso(plan + round(r["point"] * 60)),
            "range80": [iso(plan + round(r[k] * 60)) for k in ("final_lo", "final_hi")],
            "p_15_late": round(r["p_late_final"], 3),
            "scored_at": iso(ledger_epoch(r["snap_time"])),
            "minutes_before_arrival": int(r["horizon_min"]),
            "uncertain": bool(r["stale"]),
        }
        old = by_dest.get(dest)
        if old is None or item["scored_at"] > old["scored_at"]:
            by_dest[dest] = item
    if by_dest:
        return {"items": list(by_dest.values()), "why_none": None}
    ends = [c for c in t["calls"] if c["crs"] in {d for _, d in pairs}]
    if all(c["cancelled"] for c in ends):
        why = "The train is cancelled."
    elif all(c["cancelled"] or c["arr_actual"] is not None for c in ends):
        why = "The train has arrived."
    elif all(c["arr"] is None or c["arr"] - now > FIRST_HORIZON_MIN * 60 for c in ends):
        why = f"The first forecast comes {FIRST_HORIZON_MIN} minutes before arrival."
    else:
        why = "No forecast was made for this train."
    return {"items": [], "why_none": why}


@app.get("/api/status")
def status() -> dict:
    now = clock().now()
    out = freshness(now)
    ledger()
    row = board().con.execute("SELECT v FROM meta WHERE k = 'board'").fetchone()
    return {
        **out,
        "board_days": json.loads(row[0])["days"],
        "model_runs": {"arrival": AR.ARRIVAL_RUN, "connection": AR.PMISS_RUN},
        "connection_hubs": list(HUBS),
    }


@app.get("/api/stations")
def stations(q: str = Query(min_length=2, max_length=40), limit: int = Query(8, ge=1, le=20)):
    return {"stations": board().stations(q, limit)}


def stations_asked(origin: str, dest: str | None) -> tuple[str, str | None]:
    o, d = origin.upper(), dest.upper() if dest else None
    for code in filter(None, (o, d)):
        if board().station_name(code) is None:
            raise HTTPException(404, f"No station has the code {code}.")
    if o == d:
        raise HTTPException(422, "The two stations are the same.")
    return o, d


def leg_of(t: dict, o: str, d: str | None, lo: int, hi: int) -> tuple[dict, dict] | None:
    """The stop where the train leaves `o` in the window and the later stop at `d` (or its end)."""
    calls = t["calls"]
    i = next(
        (k for k, c in enumerate(calls) if c["crs"] == o and lo <= (c["dep"] or 0) <= hi), None
    )
    if i is None:
        return None
    if d:
        j = next((k for k in range(i + 1, len(calls)) if calls[k]["crs"] == d), None)
    else:
        j = len(calls) - 1
    return None if j is None or j <= i or calls[j]["arr"] is None else (calls[i], calls[j])


@app.get("/api/trains")
def trains(
    origin: str = Query(alias="from", pattern=CRS),
    dest: str | None = Query(None, alias="to", pattern=CRS),
    at: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$"),
    window_min: int = Query(120, ge=10, le=240),
    limit: int = Query(20, ge=1, le=50),
) -> dict:
    """Direct trains leaving a station from a UK local time (default now), at any station."""
    now, b = clock().now(), board()
    o, d = stations_asked(origin, dest)
    lo = uk_time(at) if at else now
    found = []
    for rid in b.candidates(o, "dep", lo, lo + window_min * 60, now):
        t = known_train(rid, now)
        if t is None:
            continue
        leg = leg_of(t, o, d, lo, lo + window_min * 60)
        if leg is None:
            continue
        found.append((t, *leg))
        if len(found) == limit:
            break
    return {
        "from": {"crs": o, "name": b.station_name(o)},
        "to": {"crs": d, "name": b.station_name(d)} if d else None,
        "searched_from": iso(lo),
        "trains": [
            {
                "rid": t["rid"],
                "operator_code": t["toc"],
                "operator": operator(t["toc"]),
                "destination": t["calls"][-1]["name"] or t["calls"][-1]["tpl"],
                "departure": stop_state(a, "dep"),
                "arrival": stop_state(z, "arr"),
            }
            for t, a, z in found
        ],
        "freshness": freshness(now),
    }


@app.get("/api/train/{rid}")
def train(rid: str = UrlPath(pattern=RID)) -> dict:
    now = clock().now()
    t = known_train(rid, now)
    if t is None:
        raise HTTPException(404, "No such train is known at this time.")
    return {**public_train(t), "prediction": predictions(t, now), "freshness": freshness(now)}


def passes(t: dict, crs: str, leg: tuple[dict, dict]) -> bool:
    """Whether the onward train goes back through the station the passenger started from."""
    return any(c["crs"] == crs and leg[0]["seq"] < c["seq"] < leg[1]["seq"] for c in t["calls"])


def best(call: dict, ev: str) -> int:
    """Actual, else expected, else planned."""
    return next(v for v in (call[f"{ev}_actual"], call[f"{ev}_est"], call[ev]) if v is not None)


def judge(a: dict, z: dict, ca: dict, cz: dict, hub: str, now: int) -> dict:
    """The chance as last scored by now, or why there is none. The model's meaning of making it:
    the first train's arrival plus the official minimum change time is no later than the second
    train's departure, given that the second train runs."""
    row = (
        ledger()
        .execute(
            "SELECT * FROM pair WHERE in_rid = ? AND out_rid = ? AND hub = ? AND snap_time <= ? "
            "ORDER BY snap_time DESC LIMIT 1",
            (a["rid"], z["rid"], hub, ledger_text(now)),
        )
        .fetchone()
    )
    need = row["mct_min"] if row else minutes_needed(hub, a["toc"], z["toc"])
    planned = round((cz["dep"] - ca["arr"]) / 60)
    first = cz["dep"] - FIRST_HORIZON_MIN * 60
    chance, why = None, None
    if ca["cancelled"]:
        why = "The first train no longer stops here."
    elif cz["cancelled"]:
        why = "The second train is cancelled here."
    elif cz["dep_actual"] is not None:
        why = "The second train has left."
    elif need is None or not need <= planned <= MAX_GAP_MIN:
        why = "This change is outside what the model covers."
    elif row is None and now < first:
        why = "The chance appears 60 minutes before the second train."
    elif row is None:
        why = "This change was not scored."
    else:
        chance = round(1 - row["p_final"], 3)
    running = not ca["cancelled"] and not cz["cancelled"]
    return {
        "hub": {"crs": hub, "name": board().station_name(hub)},
        "chance_of_making_it": chance,
        "why_none": why,
        "first_score_at": iso(first) if chance is None and row is None and now < first else None,
        "scored_at": iso(ledger_epoch(row["snap_time"])) if row else None,
        "minutes_needed": need,
        "planned_gap_min": planned,
        "expected_gap_min": round((best(cz, "dep") - best(ca, "arr")) / 60) if running else None,
        "uncertain": bool(row["stale"]) if row else None,
        "inbound": stop_state(ca, "arr"),
        "outbound": stop_state(cz, "dep"),
    }


@app.get("/api/change")
def change(
    inbound: str = Query(pattern=RID),
    outbound: str = Query(pattern=RID),
    hub: Literal["BHM", "MAN", "BRI"] = Query(),
) -> dict:
    """Will I make my change? The chance as last scored by now, with both trains' state."""
    now, b = clock().now(), board()
    a, z = known_train(inbound, now), known_train(outbound, now)
    if a is None or z is None:
        raise HTTPException(404, "One of the trains is not known at this time.")
    ca = next((c for c in a["calls"] if c["crs"] == hub and c["arr"] is not None), None)
    cz = next((c for c in z["calls"] if c["crs"] == hub and c["dep"] is not None), None)
    if ca is None or cz is None:
        raise HTTPException(422, f"Both trains must call at {b.station_name(hub)}.")
    out = judge(a, z, ca, cz, hub, now)
    near = [p for p in predictions(a, now)["items"] if p["destination"] == hub]
    return {
        **out,
        "inbound_train": {**public_train(a), "arrival_forecast": near[0] if near else None},
        "outbound_train": public_train(z),
        "freshness": freshness(now),
    }


@app.get("/api/changes")
def changes(
    origin: str = Query(alias="from", pattern=CRS),
    dest: str = Query(alias="to", pattern=CRS),
    at: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$"),
    window_min: int = Query(120, ge=10, le=240),
    limit: int = Query(8, ge=1, le=20),
) -> dict:
    """Journeys with one change at a covered station. Each first train is paired with the onward
    train that arrives soonest and leaves enough time to change on paper. A journey that a direct
    train beats at both ends is left out."""
    now, b = clock().now(), board()
    o, d = stations_asked(origin, dest)
    lo = uk_time(at) if at else now
    hi = lo + window_min * 60
    firsts = [t for r in b.candidates(o, "dep", lo, hi, now) if (t := known_train(r, now))]
    direct = [x for t in firsts if (x := leg_of(t, o, d, lo, hi)) and not x[1]["cancelled"]]
    direct = [(x["dep"], y["arr"]) for x, y in direct if not x["cancelled"]]
    firsts = [t for t in firsts if leg_of(t, o, d, lo, hi) is None]
    found, hidden = [], 0
    for hub in HUBS:
        if hub in (o, d):
            continue
        legs = [(t, *x) for t in firsts if (x := leg_of(t, o, hub, lo, hi))]
        if not legs:
            continue
        first, last = min(x[2]["arr"] for x in legs), max(x[2]["arr"] for x in legs)
        end = last + MAX_GAP_MIN * 60
        onward = []
        for r in b.candidates(hub, "dep", first, end, now):
            t = known_train(r, now)
            x = leg_of(t, hub, d, first, end) if t else None
            if x and not passes(t, o, x):
                onward.append((t, *x))
        for t, start, ca in legs:
            if start["cancelled"] or ca["cancelled"]:
                hidden += 1
                continue
            fits = []
            for z, cz, finish in onward:
                need = minutes_needed(hub, t["toc"], z["toc"])
                gap = (cz["dep"] - ca["arr"]) / 60
                if z["rid"] == t["rid"] or need is None or not need <= gap <= MAX_GAP_MIN:
                    continue
                if cz["cancelled"] or finish["cancelled"]:
                    continue
                fits.append((finish["arr"], cz["dep"], z["rid"], z, cz, finish))
            if fits:
                _, _, _, z, cz, finish = min(fits, key=lambda f: f[:3])
                if not any(q >= start["dep"] and w <= finish["arr"] for q, w in direct):
                    found.append((start, t, ca, hub, z, cz, finish))
    found.sort(key=lambda f: (f[6]["arr"], -f[0]["dep"]))
    return {
        "from": {"crs": o, "name": b.station_name(o)},
        "to": {"crs": d, "name": b.station_name(d)},
        "searched_from": iso(lo),
        "hubs": [{"crs": h, "name": b.station_name(h)} for h in HUBS],
        "cancelled_first_trains": hidden,
        "changes": [
            {
                **judge(t, z, ca, cz, hub, now),
                "inbound_rid": t["rid"],
                "outbound_rid": z["rid"],
                "inbound_operator": operator(t["toc"]),
                "outbound_operator": operator(z["toc"]),
                "start": stop_state(start, "dep"),
                "finish": stop_state(finish, "arr"),
            }
            for start, t, ca, hub, z, cz, finish in found[:limit]
        ],
        "freshness": freshness(now),
    }


# last, so that it never hides an /api path
app.mount("/", StaticFiles(directory=STATIC, html=True), name="site")

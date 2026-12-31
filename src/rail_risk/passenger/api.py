# ruff: noqa: E501
"""The passenger API: what the website calls.

It joins the train board (every station, minute by minute) with the frozen models' ledger. Both
are cut at the clock's `now`, so a replayed day behaves like a live one. Every time is returned as
UK local time with its offset. A number the models did not produce is never filled in: it is null
with the reason.
"""

import ipaddress
import json
import os
import re
import sqlite3
import sys
import threading
import time
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from fastapi import FastAPI, HTTPException, Query
from fastapi import Path as UrlPath
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, model_validator

from rail_risk.config import load_routes
from rail_risk.ingest.mct import MCT_FILE, load_mct_table, mct_lookup
from rail_risk.passenger import ask as K
from rail_risk.passenger import journeys as J
from rail_risk.passenger import pages as G
from rail_risk.passenger import past as H
from rail_risk.passenger import planner as P
from rail_risk.passenger import platforms as L
from rail_risk.passenger import push as N
from rail_risk.passenger import rights as W
from rail_risk.passenger import tickets as T
from rail_risk.passenger import timetable as TT
from rail_risk.passenger import today as Y
from rail_risk.passenger import turns as U
from rail_risk.passenger.board import Board, missed_night
from rail_risk.passenger.clock import LONDON, Clock
from rail_risk.passenger.score import Scorer
from rail_risk.serving import artifacts as AR
from rail_risk.serving import provenance as PV
from rail_risk.serving.guard import Guard

BOARD = Path(os.environ.get("RAIL_BOARD", "data/interim/passenger/board.sqlite"))
# an empty RAIL_LEDGER means that there are no train page forecasts, as in the demo
_ledger = os.environ.get("RAIL_LEDGER", "data/interim/serve/state_demo/state.sqlite")
LEDGER = Path(_ledger) if _ledger else None
GUARD = Path(os.environ.get("RAIL_GUARD", "reports/serving/guard_v2.json"))
CRS = r"^[A-Za-z]{3}$"
RID = r"^\d{15}$"
MODEL_CARD = Path(os.environ.get("RAIL_CHANGE_CARD", "reports/passenger/model.json"))
MCT = Path(os.environ.get("RAIL_MCT", MCT_FILE))
DEMO = os.environ.get("RAIL_DEMO") == "1"
MODELS = Path(os.environ.get("RAIL_CHANGE_MODELS", "data/interim/passenger/models"))
SCORECARD = MODEL_CARD.parent / "scorecard.json"
RID_OR_CHANGE = r"^\d{15}(-\d{15}-[A-Za-z]{3})?$"
PAST = Path(os.environ.get("RAIL_PAST", "data/interim/passenger/past.sqlite"))
PLATFORMS = Path(os.environ.get("RAIL_PLATFORMS", L.PLATFORMS))
FIRST_HORIZON_MIN = 60
OLD_TIMETABLE_DAYS = 14  # after this the page says so at the top
# days to come. Off unless it is named: the file's licence is not settled for a public site
TIMETABLE = Path(os.environ.get("RAIL_TIMETABLE") or "/nonexistent")
LATER_S = 2 * 3600  # how far past the second train to look for the next ones
MAX_LATER, MAX_SOONER = 3, 4
SAFER_BY = 0.1  # suggest an earlier first train when it adds at least this much
LOOK_BACK_S = 2 * 3600  # a train planned this long ago may still be about to leave
OVERDUE_S = 300  # past its expected time by this much with no report, a train may have gone
PER_MINUTE = int(
    os.environ.get("RAIL_REQUESTS_PER_MINUTE", "900")
)  # from one address; 0 is no limit. An open page asks about 9 times, and a phone network or a
# station's wifi can put a hundred people behind one address
OPERATED_BY = os.environ.get("RAIL_OPERATED_BY", "")  # who runs this site, for the privacy page
CONTACT = os.environ.get("RAIL_CONTACT", "")  # where they can be written to
STATIC = Path(__file__).parent / "static"
OPERATORS = {
    "AW": "Transport for Wales", "CC": "c2c", "CH": "Chiltern Railways", "CS": "Caledonian Sleeper",
    "EM": "East Midlands Railway", "ES": "Eurostar", "GC": "Grand Central", "GN": "Great Northern",
    "GR": "LNER", "GW": "Great Western Railway", "GX": "Gatwick Express", "HT": "Hull Trains",
    "HX": "Heathrow Express", "IL": "Island Line", "LD": "Lumo", "LE": "Greater Anglia",
    "LM": "West Midlands Trains", "LO": "London Overground", "ME": "Merseyrail", "NT": "Northern",
    "SE": "Southeastern", "SN": "Southern", "SR": "ScotRail", "SW": "South Western Railway",
    "TL": "Thameslink", "TP": "TransPennine Express", "VT": "Avanti West Coast",
    "XC": "CrossCountry", "XR": "Elizabeth line", "LF": "Lumo", "LT": "London Underground",
    "TW": "Tyne and Wear Metro", "SJ": "Sheffield Supertram", "NY": "North Yorkshire Moors Railway",
}  # fmt: skip

# no /docs: its page loads scripts from elsewhere, on the address where tickets are kept
app = FastAPI(title="Passenger API", version="1.0", docs_url=None, redoc_url=None, openapi_url=None)
_local = threading.local()


_asked: dict = {"minute": 0, "by": {}}


def visitor(address: str) -> str:
    """One home or phone holds a whole /64 of the newer addresses, so that counts as one."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return address
    return address if ip.version == 4 else str(ipaddress.ip_network((ip, 64), strict=False))


def too_many(address: str) -> bool:
    """Counts requests per address in the current minute, in this process and in memory only. The
    front door passes each visitor's address on. Behind one that doesn't, set the limit to 0."""
    address = visitor(address)
    minute = int(time.time() // 60)
    if _asked["minute"] != minute:
        _asked.update(minute=minute, by={})
    _asked["by"][address] = _asked["by"].get(address, 0) + 1
    return PER_MINUTE > 0 and _asked["by"][address] > PER_MINUTE


@app.middleware("http")
async def headers(request, call_next):
    """Answers change every minute, and the pages load nothing from anywhere else."""
    if request.url.path.startswith("/api/") and too_many(
        request.client.host if request.client else ""
    ):
        said = {"detail": "Too many requests from this address. Wait a minute and try again."}
        r = JSONResponse(said, 429, {"Retry-After": "60"})
    else:
        # minutes the visitor wants on top of the official time for every change
        more = request.query_params.get("extra", "")
        EXTRA.set(min(int(more), MOST_EXTRA) if more.isascii() and more.isdigit() else 0)
        r = await call_next(request)
    r.headers["Cache-Control"] = "no-store" if request.url.path.startswith("/api/") else "no-cache"
    r.headers["X-Content-Type-Options"] = "nosniff"
    r.headers["Referrer-Policy"] = "no-referrer"
    r.headers["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self' data:; object-src 'none'; form-action 'self'; "
        "frame-ancestors 'none'; base-uri 'none'"
    )
    # the site only ever asks where somebody is, and that answer stays on their phone
    r.headers["Permissions-Policy"] = "geolocation=(self), camera=(), microphone=(), payment=()"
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


@lru_cache(maxsize=2)
def _card_run(changed: int) -> str:
    return json.loads(MODEL_CARD.read_text())["run_id"]


@lru_cache(maxsize=2)
def _load_scorer(run: str) -> Scorer:
    return Scorer(MODELS / f"{run}.joblib", GUARD)


def scorer() -> Scorer:
    """The change model named in the model card, and no other. A promotion or a rollback rewrites
    the card, and the next request uses the new run."""
    run = _card_run(MODEL_CARD.stat().st_mtime_ns) if MODEL_CARD.exists() else None
    if run is None or not (MODELS / f"{run}.joblib").exists():
        raise HTTPException(503, "The change model is not here.")
    return _load_scorer(run)


@lru_cache(maxsize=1)
def mct_table():
    return load_mct_table(MCT)


EXTRA: ContextVar[int] = ContextVar("extra", default=0)
MOST_EXTRA = 30


@lru_cache(maxsize=4096)
def official_minutes(hub: str, arr_toc: str, dep_toc: str) -> float | None:
    return mct_lookup(mct_table(), hub, arr_toc, dep_toc)


def minutes_needed(hub: str, arr_toc: str, dep_toc: str) -> float | None:
    """The official time for a change, and what this visitor asked for on top of it."""
    n = official_minutes(hub, arr_toc, dep_toc)
    return None if n is None else n + EXTRA.get()


def operator(toc: str) -> str:
    return OPERATORS.get(toc, f"Operator {toc}")


def board() -> Board:
    b = getattr(_local, "board", None)
    if b is None:
        if not BOARD.exists():
            raise HTTPException(503, "The train board has not been built.")
        b = _local.board = Board(BOARD)
    return b


_trains: dict[int, dict] = {}
_reading = threading.Lock()
CACHE_S = 10
_MISSING: dict = {}


def known_train(rid: str, now: int) -> dict | None:
    """A train as known at the last whole 10 seconds, shared by every request in that time. It can
    be up to 10 seconds behind the clock and never ahead of it. Callers must not change it."""
    at = now - now % CACHE_S
    held = _trains.get(at)
    if held is None:
        held = _trains.setdefault(at, {})
        # requests that began a little earlier are still reading theirs, so the last few are kept
        for old in sorted(_trains.copy())[:-3]:
            _trains.pop(old, None)
    hit = held.get((BOARD, rid), _MISSING)
    if hit is _MISSING:
        with _reading:  # visitors who ask together wait for one read and share it
            hit = held.get((BOARD, rid), _MISSING)
            if hit is _MISSING:
                hit = held[BOARD, rid] = with_usual(board().train(rid, at))
    return hit


def platforms() -> L.Platforms | None:
    """Reopened when the nightly job has added a day."""
    if not PLATFORMS.exists():
        return None
    made = (PLATFORMS, PLATFORMS.stat().st_mtime_ns)
    if getattr(_local, "platforms_of", None) != made:
        _local.platforms, _local.platforms_of = L.Platforms(PLATFORMS), made
    return _local.platforms


def with_usual(t: dict | None) -> dict | None:
    """The platform the train usually has, at each stop still to come that hasn't been given one."""
    if t is None or not t["headcode"] or not (p := platforms()):
        return t
    want = [c for c in t["calls"] if not (c["dep_plat"] or c["arr_plat"] or c["dep_actual"] or c["arr_actual"] or c["cancelled"])]  # fmt: skip
    if want:
        day = f"{t['rid'][:4]}-{t['rid'][4:6]}-{t['rid'][6:8]}"
        at = [(c["tpl"], iso(c["dep"] if c["dep"] is not None else c["arr"])[11:16]) for c in want]
        for c, u in zip(want, p.of_train(t["toc"], t["headcode"], at, day), strict=True):
            c["usual"] = u
    return t


def ledger() -> sqlite3.Connection:
    """The scored ledger, refused when other model runs wrote it."""
    con = getattr(_local, "ledger", None)
    if con is None:
        if LEDGER is None or not LEDGER.exists():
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
        "label": "Demo with made-up trains. None of these trains are real."
        if DEMO
        else clock().label(),
        "made_up": DEMO,
        "now": iso(now),
        "last_message": iso(last),
        "data_age_min": age,
        "stale": stale,
        "stale_reason": reason if stale else None,
        "partial": partial(now),
        "filled": filled(now),
    }


def partial(now: int) -> bool:
    """A live board that missed a part of the night's list knows only some of today's trains."""
    return missed_night(board().con, now)


def filled(now: int) -> bool:
    """Whether what was missed today has been put in from the timetable file."""
    row = board().con.execute("SELECT v FROM meta WHERE k = 'filled'").fetchone()
    return row is not None and row[0] == str(datetime.fromtimestamp(now, LONDON).date())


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
        # on past days, for when nobody has said yet
        "usual_platform": call.get("usual") if call[f"{ev}_plat"] is None else None,
        # from the timetable file, and the feed has said nothing about it
        "timetable_only": bool(call.get("filled")),
    }


def public_train(t: dict) -> dict:
    calls = [
        {
            "crs": c["crs"],
            "name": c["name"] or c["tpl"],
            "arrival": stop_state(c, "arr") if c["arr"] is not None else None,
            "departure": stop_state(c, "dep") if c["dep"] is not None else None,
            "coaches": c["coaches"],
        }
        for c in t["calls"]
    ]
    gone = [bool(c["cancelled"]) for c in t["calls"]]
    return {
        "rid": t["rid"],
        "operator_code": t["toc"],
        "operator": operator(t["toc"]),
        "number": t["headcode"],
        "cancelled": all(gone),
        "part_cancelled": any(gone) and not all(gone),
        "why": G.why(t),
        "calls": calls,
    }


def predictions(t: dict, now: int) -> dict:
    """The newest arrival forecast per modelled destination that was scored by `now`."""
    crs = [c["crs"] for c in t["calls"]]
    pairs = [(o, d) for i, o in enumerate(crs) for d in crs[i + 1 :] if (o, d) in modelled_routes()]
    if not pairs or LEDGER is None:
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


@app.get("/api/health")
def health() -> JSONResponse:
    """For a checker outside the server: 200 only while the train data is fresh and whole."""
    try:
        f = freshness(clock().now())
        # gaps already filled from the timetable are nobody's trouble
        short = f["partial"] and not f.get("filled")
        ok, why = not (f["stale"] or short), f["stale_reason"] or ("some of today's trains are missing" if short else None)  # fmt: skip
    except (HTTPException, sqlite3.Error):
        ok, why = False, "the train board can't be read"
    return JSONResponse({"ok": ok, "why": why}, 200 if ok else 503)


@app.get("/api/status")
def status() -> dict:
    now = clock().now()
    out = freshness(now)
    if LEDGER is not None:
        ledger()
    row = board().con.execute("SELECT v FROM meta WHERE k = 'board'").fetchone()
    return {
        **out,
        "board_days": json.loads(row[0])["days"],
        "ahead": ahead_days(now),
        "run_by": {"name": OPERATED_BY or None, "contact": CONTACT or None},
        "model_runs": {
            "arrival": AR.ARRIVAL_RUN if LEDGER is not None else None,
            "connection": scorer().run_id,
        },
        "connection_hubs": [{"crs": h, "name": board().station_name(h)} for h in scorer().hubs],
    }


def timetable() -> TT.Timetable | None:
    if not TIMETABLE.exists():
        return None
    made = TIMETABLE.stat().st_mtime_ns  # a new file can take the old one's place
    if getattr(_local, "timetable_of", None) != made:
        _local.timetable, _local.timetable_of = TT.Timetable(TIMETABLE), made
    return _local.timetable


def ahead_days(now: int) -> dict | None:
    """The first and last day that can be planned, always after today."""
    t = timetable()
    if t is None:
        return None
    first = max(
        t.meta["first"], str(datetime.fromtimestamp(now, LONDON).date() + timedelta(days=1))
    )
    return {"first": first, "last": t.meta["last"], "made": t.meta["made"]} if first <= t.meta["last"] else None  # fmt: skip


def how_to_change(legs: list[dict], say) -> str | None:
    """In words, what happens between the trains. None for a direct train."""
    parts, was = [], None
    for x in legs:
        if x["how"]:
            by = x["how"] if x["how"] in ("walk", "cross town") else f"take the {x['how']}"
            way = f"{by} to {say(x['to'])}"
            if was is None:
                parts.append(f"{way} first")
            elif x is legs[-1]:
                parts.append(f"get off at {say(x['from'])} and {way}")
            else:
                parts.append(f"change at {say(x['from'])} ({way})")
        elif was is not None and not was["how"]:
            parts.append(f"change at {say(x['from'])}")
        was = x
    return ", then ".join(parts) or None


def plan_day(o: str, d: str, on: date, way: str | None = None) -> list[dict]:
    """Every journey of a day to come. A page asks for the same day again and again."""
    t = timetable()
    return _plan_day(o, d, on, TIMETABLE.stat().st_mtime_ns, t, way)


_days_planned: dict = {}


def _plan_day(o: str, d: str, on: date, made: int, t: TT.Timetable, way: str | None) -> list[dict]:  # fmt: skip
    key = (o, d, on, made, way, EXTRA.get())
    if key not in _days_planned:
        if len(_days_planned) > 300:
            _days_planned.clear()
        _days_planned[key] = t.plan(o, d, on, 0, 28 * 60, minutes_needed, way)
    return _days_planned[key]


def next_day_with_trains(o: str, d: str, after: date, last: str) -> str | None:
    """The next day of the coming week with a journey, for when a day has none."""
    for n in range(1, 8):
        on = after + timedelta(days=n)
        if str(on) > last:
            return None
        if plan_day(o, d, on):
            return str(on)
    return None


def show_leg(x: dict, at) -> dict:
    say = lambda crs: board().station_name(crs) or crs  # noqa: E731
    return {
        "from": {"crs": x["from"], "name": say(x["from"])}, "to": {"crs": x["to"], "name": say(x["to"])},
        "departure": at(x["dep"]), "arrival": at(x["arr"]), "platform": x["plat"],
        "operator": x["toc"] and operator(x["toc"]), "toc": x["toc"], "number": None if x["bus"] else x.get("hc"), "bus": x["bus"], "how": x["how"], "rid": x.get("rid"),
    }  # fmt: skip


def plan_id(j: dict) -> str:
    """Names a journey of a day by its times and trains, so that a link survives a new timetable."""
    return "-".join([str(j["dep"]), str(j["arr"]), *(x["hc"] or x["from"] for x in j["legs"])])


def show_plan(on: date, j: dict, by: int | None = None, record: bool = False, strip: bool = False) -> dict:  # fmt: skip
    """A journey as the page reads it. With `record`, how each train did on earlier days, and for
    a direct train with a deadline, on how many of those days it would have been in time."""
    at = lambda m: TT.clock(on, m)  # noqa: E731
    legs, in_time = [show_leg(x, at) for x in j["legs"]], None
    for x, out in zip(j["legs"], legs, strict=True):
        past, usual = [], None
        if record and x["hc"] and not x["bus"]:
            past, usual = G.past_days(sys.modules[__name__], x, out["arrival"], on)
        out["record"] = G.R.summary(past, H.day_kind(str(on)), strip)
        if out["record"] and usual != out["arrival"][11:16]:
            out["record"]["usually_due"] = usual
        if by is not None and len(legs) == 1 and out["record"]:
            made = sum(late != G.R.GONE and x["arr"] + late <= by for _, late, _ in past)
            in_time = {"made": made, "days": len(past), "day_kind": H.day_kind(str(on))}
    return {
        "id": plan_id(j), "departure": at(j["dep"]), "arrival": at(j["arr"]), "minutes": j["arr"] - j["dep"],
        "overtaken": j["overtaken"], "legs": legs, "in_time": in_time,
        "change": how_to_change(j["legs"], lambda crs: board().station_name(crs) or crs),
    }  # fmt: skip


def plan_ahead(o: str, d: str, on: date, lo: int, hi: int, way: str | None = None) -> list[dict]:
    return [show_plan(on, j) for j in plan_day(o, d, on, way) if lo <= j["dep"] <= hi]


def _minutes(text: str) -> int:
    return int(text[:2]) * 60 + int(text[3:])


WAY = r"^(via|avoid)-[A-Z]{3}$"  # through a station, or away from it


def way_asked(way: str | None, o: str, d: str) -> str | None:
    if not way:
        return None
    crs = way.split("-")[1]
    if crs in (o, d):
        raise HTTPException(422, "Choose a station other than the start and the end.")
    if board().station_name(crs) is None:
        raise HTTPException(422, "We don't know that station.")
    return way


@app.get("/api/ahead")
def ahead(
    on: date,
    origin: str = Query(alias="from", pattern=CRS),
    dest: str = Query(alias="to", pattern=CRS),
    at: str = Query("06:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$"),
    by: str | None = Query(None, pattern=r"^([01]\d|2[0-3]):[0-5]\d$"),
    direct: bool = False,
    way: str | None = Query(None, pattern=WAY),
) -> dict:
    """Journeys on a day to come, by the timetable. With `by`, the last ones that get there by
    then, latest first. No live times and no chances."""
    now = clock().now()
    days = ahead_days(now)
    if days is None:
        raise HTTPException(503, "Trains for other days aren't loaded here.")
    o, d = stations_asked(origin, dest)
    if not days["first"] <= str(on) <= days["last"]:
        raise HTTPException(422, "We only have trains for the next 12 weeks. Choose another day.")
    way = way_asked(way, o, d)
    all_day = plan_day(o, d, on, way)
    end = _minutes(by) if by else None
    if by:
        found = sorted(
            (j for j in all_day if j["arr"] <= end and not j["overtaken"]),
            key=lambda j: (-j["dep"], j["arr"]),
        )
    else:
        found = [j for j in all_day if j["dep"] >= _minutes(at)]
    if direct is True:
        found = [j for j in found if len(j["legs"]) == 1]
    most = 6 if by else 12
    return {
        "from": {"crs": o, "name": board().station_name(o)}, "to": {"crs": d, "name": board().station_name(d)},
        "on": str(on), "at": at, "by": by, "direct": direct is True, "way": way and {"kind": way.split("-")[0], "crs": way[-3:], "name": board().station_name(way[-3:])}, "made": days["made"], "journeys": [show_plan(on, j, end, True) for j in found[:most]], "more": len(found) > most,
        "first": TT.clock(on, all_day[0]["dep"]) if all_day else None, "last": TT.clock(on, all_day[-1]["dep"]) if all_day else None,
        "next_day": None if all_day or way else next_day_with_trains(o, d, on, days["last"]),
        "old": (datetime.fromtimestamp(now, LONDON).date() - date.fromisoformat(days["made"])).days > OLD_TIMETABLE_DAYS,
        "fastest_min": min((j["arr"] - j["dep"] for j in all_day), default=None), "freshness": freshness(now),
    }  # fmt: skip


def one_plan(
    origin: str, dest: str, on: date, ident: str, way: str | None = None
) -> tuple[str, str, dict]:
    if ahead_days(clock().now()) is None:
        raise HTTPException(503, "Trains for other days aren't loaded here.")
    o, d = stations_asked(origin, dest)
    if not timetable().covers(on):
        raise HTTPException(422, "We only have trains for the next 12 weeks. Choose another day.")
    j = next((j for j in plan_day(o, d, on, way) if plan_id(j) == ident), None)
    if j is None and EXTRA.get():  # found before they asked for more time at each change
        EXTRA.set(0)
        j = next((j for j in plan_day(o, d, on, way) if plan_id(j) == ident), None)
    if j is None:
        raise HTTPException(404, "That journey isn't in the timetable any more. Search again.")
    return o, d, j


PLAN_ID = r"^\d{1,4}-\d{1,4}(-[A-Z0-9]{0,4}){1,7}$"


@app.get("/api/ahead/journey")
def ahead_journey(
    on: date,
    ident: str = Query(alias="id", pattern=PLAN_ID),
    origin: str = Query(alias="from", pattern=CRS),
    dest: str = Query(alias="to", pattern=CRS),
    way: str | None = Query(None, pattern=WAY),
) -> dict:
    """One journey of a day to come: every stop of each train, and how each train usually does."""
    now = clock().now()
    o, d, j = one_plan(origin, dest, on, ident, way)
    out = show_plan(on, j, None, True, True)
    say = lambda crs: board().station_name(crs) or crs  # noqa: E731
    for x, leg, then in zip(j["legs"], out["legs"], [*j["legs"][1:], None], strict=True):
        leg["to_platform"] = x["to_plat"]
        leg["wait_min"] = then["dep"] - x["arr"] if then else None
        leg["needed_min"] = minutes_needed(x["to"], x["toc"], then["toc"]) if then and x["toc"] and then["toc"] else None  # fmt: skip
        leg["stops"] = [
            {"name": say(c["crs"]), "arrival": None if c["arr"] is None else TT.clock(on, c["arr"]), "departure": None if c["dep"] is None else TT.clock(on, c["dep"]),
             "platform": c["plat"], "ridden": c["ridden"]}
            for c in (timetable().stops(x) if x["key"] else ())
        ]  # fmt: skip
    return {"from": {"crs": o, "name": say(o)}, "to": {"crs": d, "name": say(d)}, "on": str(on), "made": timetable().meta["made"], "journey": out, "freshness": freshness(now)}  # fmt: skip


@app.get("/api/ahead/journey.ics")
def ahead_calendar(
    on: date,
    ident: str = Query(alias="id", pattern=PLAN_ID),
    origin: str = Query(alias="from", pattern=CRS),
    dest: str = Query(alias="to", pattern=CRS),
    way: str | None = Query(None, pattern=WAY),
) -> Response:
    """The journey as a calendar entry, for any phone or computer."""
    o, d, j = one_plan(origin, dest, on, ident, way)
    p = show_plan(on, j)
    parts = [f"{hm(x['departure'])} to {hm(x['arrival'])}: {x['how'] or ('bus' if x['bus'] else 'train')} to {x['to']['name']}" for x in p["legs"]]  # fmt: skip
    return calendar_file(f"{on}-{o}-{d}-{ident}", p["departure"], p["arrival"], p["legs"][0]["from"]["name"], p["legs"][-1]["to"]["name"], parts)  # fmt: skip


def calendar_file(ident: str, start: str, end: str, a: str, z: str, parts: list[str]) -> Response:
    utc = lambda t: datetime.fromisoformat(t).astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")  # noqa: E731
    clean = lambda t: re.sub(r"([\\,;])", r"\\\1", t)  # noqa: E731
    text = "\\n".join(clean(x) for x in [*parts, "Times are from the timetable and can change. Check on the day."])  # fmt: skip
    rows = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Will I make my change//EN", "BEGIN:VEVENT",
            f"UID:{ident}@will-i-make-my-change", f"DTSTAMP:{datetime.now(UTC):%Y%m%dT%H%M%SZ}",
            f"DTSTART:{utc(start)}", f"DTEND:{utc(end)}",
            f"SUMMARY:{clean(a)} to {clean(z)}",
            f"LOCATION:{clean(a)}", f"DESCRIPTION:{text}", "END:VEVENT", "END:VCALENDAR"]  # fmt: skip
    # a line of a calendar file is at most 75 bytes, and goes on after a space
    folded = [
        r[:70] + "".join("\r\n " + r[i : i + 69] for i in range(70, len(r), 69)) for r in rows
    ]
    return Response("\r\n".join(folded) + "\r\n", media_type="text/calendar; charset=utf-8", headers={"Content-Disposition": 'attachment; filename="journey.ics"'})  # fmt: skip


@app.get("/api/journey.ics")
def today_calendar(
    mine: str = Query(pattern=RID_OR_CHANGE),
    origin: str = Query(alias="from", pattern=CRS),
    dest: str = Query(alias="to", pattern=CRS),
) -> Response:
    """A journey of today as a calendar entry, at its planned times."""
    now = clock().now()
    o, d = stations_asked(origin, dest)
    me, say = _mine(mine, o, d, now), board().station_name
    a, z = iso(me["start"]["dep"]), iso(me["finish"]["arr"])
    parts = [f"Leaves {say(o)} at {hm(a)}", f"Arrives {say(d)} at {hm(z)}"]
    if me["hub"]:
        parts.insert(1, f"Change at {say(me['hub'])}")
    return calendar_file(f"{mine}-{o}-{d}", a, z, say(o), say(d), parts)


@app.get("/api/bus/{rid}")
def bus(rid: str = UrlPath(pattern=RID)) -> dict:
    """One replacement bus and its stops, by its timetable."""
    now = clock().now()
    calls = [c for c in board().bus(rid, now) if c["crs"]]
    if not calls:
        raise HTTPException(404, "We don't know that bus. It may have been taken out.")
    return {
        "rid": rid, "operator": operator(calls[0]["toc"]), "freshness": freshness(now),
        "stops": [{"crs": c["crs"], "name": board().station_name(c["crs"]), "arrival": c["arr"] and iso(c["arr"]), "departure": c["dep"] and iso(c["dep"]),
                   "platform": None, "cancelled": bool(c["cancelled"])} for c in calls],
    }  # fmt: skip


# ---- today, when a bus does part of the way


def bus_and_train(o: str, d: str, lo: int, hi: int, now: int) -> list[dict]:
    """Journeys of two parts today where at least one is a replacement bus, or one bus and a walk.
    Trains count at their expected times. Buses send none, so theirs are the timetable's."""
    b, wait = board(), TT.MAX_WAIT * 60
    out_of = b.bus_runs(o, "dep", lo, hi, now)
    into = b.bus_runs(d, "arr", lo, hi + 5 * 3600, now)
    if not out_of and not into:
        return []
    row = lambda a, z, dep, arr, toc, bus, plat=None, rid=None: {"rid": rid, "from": a, "to": z, "dep": dep, "arr": arr, "plat": plat, "toc": toc, "bus": bus, "how": None}  # noqa: E731,E501  # fmt: skip

    def rides(calls: list[dict], a: str, zs=None) -> list[dict]:
        """The bus from its stop at `a` to each later stop."""
        c = next((c for c in calls if c["crs"] == a and c["dep"] is not None), None)
        if c is None or c["cancelled"]:
            return []
        return [row(a, z["crs"], c["dep"], z["arr"], c["toc"], True, None, c["rid"]) for z in calls
                if z["seq"] > c["seq"] and z["arr"] is not None and z["crs"] and not z["cancelled"] and (zs is None or z["crs"] in zs)]  # fmt: skip

    def trains(a: str, z: str, first: int, last: int) -> list[dict]:
        return [row(a, z, best(x, "dep"), best(y, "arr"), t["toc"], False, x["dep_plat"], t["rid"]) for t, x, y in trains_between(a, z, first, last, now)
                if not (x["cancelled"] or y["cancelled"]) and catchable(x, lo, now if lo <= now else None)]  # fmt: skip

    starts = [r for calls in out_of for r in rides(calls, o)]
    direct = [r for r in starts if r["to"] == d]
    direct += trains(o, d, lo, hi)
    found = [{"dep": r["dep"], "arr": r["arr"], "legs": [r]} for r in direct]

    def join(first: dict, seconds: list[dict]) -> None:
        good = []
        for x in seconds:
            need = minutes_needed(first["to"], first["toc"], x["toc"])
            if need is not None and need * 60 <= x["dep"] - first["arr"] <= wait:
                good.append(x)
        if good:
            x = min(good, key=lambda x: (x["arr"], x["dep"]))
            found.append({"dep": first["dep"], "arr": x["arr"], "legs": [first, x]})

    # a bus, and then a train or another bus
    by_stop: dict[str, list] = {}
    for r in starts:
        if r["to"] != d:
            by_stop.setdefault(r["to"], []).append(r)
    for stop, firsts in by_stop.items():
        first, last = min(r["arr"] for r in firsts), max(r["arr"] for r in firsts) + wait
        seconds = trains(stop, d, first, last)
        seconds += [r for calls in into for r in rides(calls, stop, {d})]
        for r in firsts:
            join(r, seconds)
    # a train, and then a bus
    ends: dict[str, list] = {}
    for calls in into:
        for c in calls:
            if c["crs"] and c["crs"] not in (o, d) and c["dep"] is not None:
                ends.setdefault(c["crs"], []).extend(rides(calls, c["crs"], {d}))
    for stop, seconds in ends.items():
        for r in trains(o, stop, lo, hi):
            join(r, seconds)
    # a bus to a station close by, and a walk
    t = timetable()
    today = datetime.fromtimestamp(lo, LONDON).date()
    for w in t._walks(d, today) if t else ():
        off = minutes_needed(w[0], "", "")
        for r in by_stop.get(w[0], ()) if off is not None else ():
            dep = r["arr"] + int(off) * 60
            foot = {**row(w[0], d, dep, dep + w[1] * 60, None, False), "how": w[2]}
            found.append({"dep": r["dep"], "arr": foot["arr"], "legs": [r, foot]})
    say = lambda crs: b.station_name(crs) or crs  # noqa: E731
    return [
        {"departure": iso(j["dep"]), "arrival": iso(j["arr"]), "minutes": round((j["arr"] - j["dep"]) / 60), "overtaken": False,
         "legs": [show_leg(x, iso) for x in j["legs"]], "change": how_to_change(j["legs"], say)}
        for j in TT.tidy(found) if len(j["legs"]) > 1
    ][:8]  # fmt: skip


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


def window(at: str | None, minutes: int, now: int) -> tuple[int, int, int]:
    """Where a search starts and ends, and the earliest planned departure it has to look at."""
    lo = uk_time(at) if at else now
    row = board().con.execute("SELECT v FROM meta WHERE k = 'board'").fetchone()
    days = [datetime.fromisoformat(d).replace(tzinfo=LONDON) for d in json.loads(row[0])["days"]]
    if not days:
        raise HTTPException(503, "The timetable is still coming in. Try again in a few minutes.")
    end = days[-1] + timedelta(days=1)
    if board().con.execute("SELECT 1 FROM meta WHERE k = 'since'").fetchone():
        # live, the trains after midnight are known the evening before; the rest come in the night
        end = end.replace(hour=G.NIGHT_ENDS)
        if lo >= end.timestamp():
            raise HTTPException(422, "Trains for then aren't in yet. Each day's timetable comes in overnight, by about 4 in the morning.")  # fmt: skip
    if not days[0].timestamp() <= lo < end.timestamp():
        raise HTTPException(422, "No timetable is loaded for that time.")
    return lo, lo + minutes * 60, lo if at else lo - LOOK_BACK_S


def catchable(c: dict, lo: int, now: int | None) -> bool:
    """Whether a departure belongs in a search from `lo`. With `now` the question is what can still
    be caught: a late train counts until it leaves, and one that has left does not."""
    if now is None:
        return c["dep"] >= lo
    if c["dep_actual"] is not None:
        return False
    return max(c["dep"], c["dep_est"] or 0) >= now or (c["dep_delayed"] and c["dep_est"] is None)


def leg_of(
    t: dict, o: str, d: str | None, lo: int, hi: int, now: int | None = None
) -> tuple[dict, dict] | None:
    """The stop where the train leaves `o` in the window and the later stop at `d` (or its end)."""
    calls = t["calls"]
    i = next(
        (
            k for k, c in enumerate(calls)
            if c["crs"] == o and c["dep"] is not None and c["dep"] <= hi and catchable(c, lo, now)
        ),
        None,
    )  # fmt: skip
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
    lo, _, _ = window(at, window_min, now)
    found = find_trains(o, d, at, window_min, now, limit)
    full = Y.fullness(sys.modules[__name__], [t["rid"] for t, *_ in found], now)
    return {
        "from": {"crs": o, "name": b.station_name(o)},
        "to": {"crs": d, "name": b.station_name(d)} if d else None,
        "searched_from": iso(lo),
        "trains": [
            {
                "rid": t["rid"],
                "operator_code": t["toc"],
                "operator": operator(t["toc"]),
                "number": t["headcode"],
                "destination": t["calls"][-1]["name"] or t["calls"][-1]["tpl"],
                "departure": stop_state(a, "dep"),
                "arrival": stop_state(z, "arr"),
                "stops": sum(a["seq"] < c["seq"] < z["seq"] for c in t["calls"]),
                "coaches": a["coaches"],
                "full": full.get(t["rid"]),
                "why": G.why(t),
                "record": G.record(sys.modules[__name__], t, z),
            }
            for t, a, z in found
        ],
        "buses": buses_out(o, d, lo, lo + window_min * 60, now),
        # a bus from here to somewhere else on the way may be part of the journey
        "mixed": bus_and_train(o, d, lo, lo + window_min * 60, now) if d else [],
        "notes": Y.notes_for(sys.modules[__name__], now, [o, d], (o, d)) if d else [],
        "buses_elsewhere": len(b.buses(o, None, lo, lo + window_min * 60, now)) if d else 0,
        "freshness": freshness(now),
    }


def buses_out(o: str, d: str | None, lo: int, hi: int, now: int) -> list[dict]:
    """Buses in place of trains, by their timetable. They send no live times."""
    return [
        {"rid": x["rid"], "operator": operator(x["toc"]), "departure": iso(x["dep"]),
         "arrival": iso(x["arr"]), "to": board().station_name(x["to"])}
        for x in board().buses(o, d, lo, hi, now)[:20]
    ]  # fmt: skip


def find_trains(
    o: str, d: str | None, at: str | None, minutes: int, now: int, limit: int
) -> list[tuple[dict, dict, dict]]:
    """Direct trains with their stop at `o` and the later one at `d`, or their last."""
    lo, hi, early = window(at, minutes, now)
    found = []
    for rid in board().candidates(o, "dep", early, hi, now, waiting=not at):
        t = known_train(rid, now)
        if t is None:
            continue
        leg = leg_of(t, o, d, lo, hi, None if at else now)
        if leg is None:
            continue
        found.append((t, *leg))
        if len(found) == limit:
            break
    return found


@app.get("/api/train/{rid}")
def train(
    rid: str = UrlPath(pattern=RID), dest: str | None = Query(None, alias="to", pattern=CRS)
) -> dict:
    now, me = clock().now(), sys.modules[__name__]
    t = known_train(rid, now)
    if t is None:
        raise HTTPException(404, "No such train is known at this time.")
    p = predictions(t, now)
    # its record is for the stop asked about, or the last one
    stops = [c for c in t["calls"] if c["arr"] is not None]
    end = next(
        (c for c in stops if dest and c["crs"] == dest.upper()), stops[-1] if stops else None
    )
    ends = [c for c in t["calls"] if c["arr"] is not None]
    shown = {x["destination"] for x in p["items"]}
    # the last stop always gets a range; the stops the arrival model covers get theirs as well
    p["items"] = [v for c in ends if c["crs"] in shown or c is ends[-1]
                  if best(c, "arr") - now <= H.MAX_LEAD * 60 and (v := arrival_view(t, c, now))]  # fmt: skip
    if p["items"]:
        p["why_none"] = None
    elif ends and ends[-1]["arr_actual"] is not None:
        p["why_none"] = "The train has arrived."
    elif ends and not ends[-1]["cancelled"]:
        p["why_none"] = f"The first forecast comes {H.MAX_LEAD // 60} hours before arrival."
    return {
        **public_train(t),
        "prediction": p,
        "warning": turn_out(t, now),
        "record": end and G.record(sys.modules[__name__], t, end, strip=True),
        "record_at": end and (end["name"] or end["tpl"]),
        "loading": Y.coaches(me, rid, now),
        "notes": Y.notes_for(
            me,
            now,
            [c["crs"] for c in t["calls"] if c["dep_actual"] is None],
            (dest and dest.upper(),),
        ),
        "freshness": freshness(now),
    }


def passes(t: dict, crs: str, leg: tuple[dict, dict]) -> bool:
    """Whether the onward train goes back through the station the passenger started from."""
    return any(c["crs"] == crs and leg[0]["seq"] < c["seq"] < leg[1]["seq"] for c in t["calls"])


def best(call: dict, ev: str) -> int:
    """Actual, else expected, else planned."""
    return next(v for v in (call[f"{ev}_actual"], call[f"{ev}_est"], call[ev]) if v is not None)


@dataclass
class Change:
    """A first train, a second train and the stops where they meet."""

    a: dict
    ca: dict
    z: dict
    cz: dict
    hub: str
    start: dict | None = None
    finish: dict | None = None

    @property
    def need(self) -> float | None:
        return minutes_needed(self.hub, self.a["toc"], self.z["toc"])

    @property
    def gap(self) -> float:
        return (self.cz["dep"] - self.ca["arr"]) / 60

    def fits(self) -> bool:
        """Possible on paper and inside what the model was trained on."""
        same = self.ca["tpl"] == self.cz["tpl"] and self.a["rid"] != self.z["rid"]
        return same and self.need is not None and self.need <= self.gap <= scorer().max_gap


def judge(changes: list[Change], now: int) -> list[dict]:
    """The chance for each change as things stand, or why there is none. The model's meaning of
    making it: the first train's arrival plus the official minimum change time is no later than
    the second train's departure, given that the second train runs."""
    at = now - now % CACHE_S  # the minute the trains themselves are read at
    ask = [
        {"in_rid": c.a["rid"], "out_rid": c.z["rid"], "hub": c.hub, "tpl": c.ca["tpl"], "mct_min": c.need}
        for c in changes
        if c.fits()
    ]  # fmt: skip
    got = iter(scorer().score(board(), ask, at) if ask else [])
    out = []
    for c in changes:
        s = next(got) if c.fits() else None
        lead = scorer().max_lead * 60
        first = c.cz["dep"] - lead
        chance, why = None, None
        if c.start and c.start["cancelled"]:
            why = f"The first train is cancelled at {c.start['name']}."
        elif c.finish and c.finish["cancelled"]:
            why = f"The second train is cancelled at {c.finish['name']}."
        elif c.ca["cancelled"]:
            why = "The first train no longer stops here."
        elif c.cz["cancelled"]:
            why = "The second train is cancelled here."
        elif c.cz["dep_actual"] is not None:
            why = "The second train has left."
        elif board().joined(c.a["rid"], c.z["rid"], c.ca["tpl"], at):
            why = "These trains join or split here, so you may not need to change. Ask staff which coaches to use."
        elif c.ca["tpl"] != c.cz["tpl"]:
            why = "These trains use separate parts of the station, which the model doesn't cover."
        elif EXTRA.get() and c.need is not None and c.gap < c.need <= c.gap + EXTRA.get():
            why = f"The timetable leaves {c.gap:.0f} minutes here, and you asked for {c.need:.0f}. Choose a later train, or change your settings."
        elif not c.fits():
            why = "This change is outside what the model covers."
        elif at < first:
            why = f"The chance appears {lead // 3600} hours before the second train."
        elif at > best(c.cz, "dep") + OVERDUE_S:
            why = "The second train should have left by now, but no report has come in."
        elif at > c.cz["dep"] - scorer().min_lead * 60:
            why = "The second train is too late for the model to cover. Go by the gap now."
        elif s is None:
            why = "There isn't enough data to work this out."
        else:
            chance = round(1 - s["p_miss"], 3)
        off = any(x["cancelled"] for x in (c.ca, c.cz, c.start, c.finish) if x)
        live = chance is not None
        # a train still on its way cannot arrive in the past, and past the whole range it has
        # probably arrived unreported
        due = s["arrival"] if live and not s["arrived"] and s["arrival"][2] >= at else None
        out.append({
            "hub": {"crs": c.hub, "name": board().station_name(c.hub)},
            "chance_of_making_it": chance,
            "why_none": why,
            "off": off,
            "first_score_at": iso(first) if not live and c.fits() and at < first else None,
            "scored_at": iso(at) if live else None,
            "minutes_needed": c.need,
            "extra_min": EXTRA.get(),
            "planned_gap_min": round(c.gap),
            "expected_gap_min": None if off else round((best(c.cz, "dep") - best(c.ca, "arr")) / 60),
            "uncertain": s["stale"] if live else None,
            "inbound": stop_state(c.ca, "arr"),
            "outbound": stop_state(c.cz, "dep"),
            "arrival_range": [iso(max(round(v), at)) for v in due] if due else None,
        })  # fmt: skip
    return out


def trains_between(o: str, d: str, lo: int, hi: int, now: int) -> list[tuple[dict, dict, dict]]:
    """Direct trains with their stop at `o` in the window and the later stop at `d`."""
    out = []
    for rid in board().candidates(o, "dep", lo, hi, now, dest=d):
        t = known_train(rid, now)
        x = leg_of(t, o, d, lo, hi) if t else None
        if x:
            out.append((t, *x))
    return out


@app.get("/api/change")
def change(
    inbound: str = Query(pattern=RID),
    outbound: str = Query(pattern=RID),
    hub: str = Query(pattern=CRS),
    origin: str | None = Query(None, alias="from", pattern=CRS),
    dest: str | None = Query(None, alias="to", pattern=CRS),
) -> dict:
    """Will I make my change? With both ends of the journey it also says what to do if not: the
    trains after this one, and an earlier first train that makes the change safer."""
    now, b, hub = clock().now(), board(), hub.upper()
    if hub not in scorer().hubs:
        raise HTTPException(422, "Changes at that station aren't covered yet.")
    a, z = known_train(inbound, now), known_train(outbound, now)
    if a is None or z is None:
        raise HTTPException(404, "One of the trains is not known at this time.")
    ca = next((c for c in a["calls"] if c["crs"] == hub and c["arr"] is not None), None)
    cz = next((c for c in z["calls"] if c["crs"] == hub and c["dep"] is not None), None)
    if ca is None or cz is None:
        raise HTTPException(422, f"Both trains must call at {b.station_name(hub)}.")
    own = end = None
    if origin:
        o, _ = stations_asked(origin, hub)
        own = next(
            (
                c
                for c in a["calls"]
                if c["crs"] == o and c["dep"] is not None and c["seq"] < ca["seq"]
            ),
            None,
        )
    if dest:
        _, d = stations_asked(hub, dest)
        end = next(
            (
                c
                for c in z["calls"]
                if c["crs"] == d and c["arr"] is not None and c["seq"] > cz["seq"]
            ),
            None,
        )
    this = Change(a, ca, z, cz, hub, own, end)
    later, sooner = [], []
    if dest:
        later = later_changes(this, d, now)
    if own and not ca["arr_actual"] and own["dep"] > now:
        for t, x, y in trains_between(o, hub, now, own["dep"] - 1, now):
            c = Change(t, y, z, cz, hub, start=x)
            if y["arr"] < ca["arr"] and c.fits() and not (x["cancelled"] or y["cancelled"]):
                sooner.append(c)
        sooner = sooner[-MAX_SOONER:]
    got = judge([this, *later, *sooner], now)
    out, after, before = got[0], got[1 : 1 + len(later)], got[1 + len(later) :]
    p = out["chance_of_making_it"]
    if p is None and out["off"] and not cz["cancelled"] and not (end and end["cancelled"]):
        p = 0.0  # only the first train is lost, so any earlier one that works is better
    safer = [
        (c, g) for c, g in zip(sooner, before, strict=True)
        if p is not None and (g["chance_of_making_it"] or 0) >= p + SAFER_BY
    ]  # fmt: skip
    return {
        **out,
        "inbound_train": public_train(a),
        "outbound_train": public_train(z),
        "trip": trip_out(
            whole_trip(this, out, list(zip(later, after, strict=True)), now), end["arr"]
        )
        if end
        else None,
        "past": past_days(this),
        "warnings": [turn_out(a, now), turn_out(z, now)],
        "ticket_rule": ticket_rule(),
        "if_missed": [
            {
                "rid": c.z["rid"],
                "operator": operator(c.z["toc"]),
                "number": c.z["headcode"],
                "departure": g["outbound"],
                "arrival": stop_state(c.finish, "arr"),
                "chance_of_making_it": g["chance_of_making_it"],
                "expected_gap_min": g["expected_gap_min"],
                "ticket": J.ticket_note({"dep": cz["dep"]}, c.z["toc"], c.cz["dep"])
                if cz["cancelled"]
                else None,
            }
            for c, g in zip(later, after, strict=True)
        ],
        "safer_start": {
            "inbound_rid": safer[-1][0].a["rid"],
            "departure": stop_state(safer[-1][0].start, "dep"),
            "chance_of_making_it": safer[-1][1]["chance_of_making_it"],
        }
        if safer
        else None,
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
    """Journeys with one change at a covered station. Each first train is paired, at each station,
    with the onward train that arrives soonest and leaves enough time to change on paper. Journeys
    that a direct train or a better change beats at every point are left out."""
    now, b = clock().now(), board()
    o, d = stations_asked(origin, dest)
    lo, _, _ = window(at, window_min, now)
    both, hidden = find_changes(o, d, at, window_min, now)
    return {
        "from": {"crs": o, "name": b.station_name(o)},
        "to": {"crs": d, "name": b.station_name(d)},
        "searched_from": iso(lo),
        "cancelled_first_trains": len(hidden),
        "changes": [
            {
                **g,
                "inbound_rid": c.a["rid"],
                "outbound_rid": c.z["rid"],
                "inbound_operator": operator(c.a["toc"]),
                "outbound_operator": operator(c.z["toc"]),
                "start": stop_state(c.start, "dep"),
                "finish": stop_state(c.finish, "arr"),
                "past": past_days(c),
            }
            for c, g in both[:limit]
        ],
        "freshness": freshness(now),
    }


def find_changes(o: str, d: str, at: str | None, minutes: int, now: int) -> tuple[list, set]:
    """([(change, what judge says)], first trains left out because they are cancelled)"""
    b = board()
    lo, hi, early = window(at, minutes, now)
    live = None if at else now
    rids = b.candidates(o, "dep", early, hi, now, waiting=not at)
    firsts = [t for r in rids if (t := known_train(r, now))]
    legs = {t["rid"]: leg_of(t, o, d, lo, hi, live) for t in firsts}
    # a direct train that no longer gets there can still be the first half of a journey
    runs = {r: x for r, x in legs.items() if x and not (x[0]["cancelled"] or x[1]["cancelled"])}
    direct = [(x["dep"], y["arr"]) for x, y in runs.values()]
    firsts = [t for t in firsts if t["rid"] not in runs]
    found, hidden = [], set()
    for hub in scorer().hubs:
        if hub in (o, d):
            continue
        legs = [(t, *x) for t in firsts if (x := leg_of(t, o, hub, lo, hi, live))]
        if not legs:
            continue
        first, last = min(x[2]["arr"] for x in legs), max(x[2]["arr"] for x in legs)
        end = last + scorer().max_gap * 60
        onward = [x for x in trains_between(hub, d, first, end, now) if not passes(x[0], o, x[1:])]
        for t, start, ca in legs:
            if start["cancelled"] or ca["cancelled"]:
                hidden.add(t["rid"])
                continue
            fits = [
                c for z, cz, finish in onward
                if not (cz["cancelled"] or finish["cancelled"])
                and (c := Change(t, ca, z, cz, hub, start, finish)).fits()
            ]  # fmt: skip
            if fits:
                c = min(fits, key=lambda c: (c.finish["arr"], c.cz["dep"], c.z["rid"]))
                if not any(q >= start["dep"] and w <= c.finish["arr"] for q, w in direct):
                    found.append(c)
    both = list(zip(found, judge(found, now), strict=True))

    def beaten(i: int) -> bool:
        c, g = both[i]
        for j, (c2, g2) in enumerate(both):
            p, p2 = g["chance_of_making_it"], g2["chance_of_making_it"]
            k, k2 = (p, p2) if None not in (p, p2) else (c.gap - c.need, c2.gap - c2.need)
            mine = (c.start["dep"], -c.finish["arr"], k, -i)
            other = (c2.start["dep"], -c2.finish["arr"], k2, -j)
            if j != i and all(y >= x for x, y in zip(mine[:3], other[:3], strict=True)):
                if other > mine or mine[:3] != other[:3]:
                    return True
        return False

    both = [x for i, x in enumerate(both) if not beaten(i)]
    both.sort(key=lambda x: (x[0].finish["arr"], -x[0].start["dep"]))
    return both, hidden


@lru_cache(maxsize=1)
def spread() -> H.Spread:
    return H.Spread()


def past_days(c: Change) -> dict | None:
    """How this change went on earlier days, by its timetable."""
    con = getattr(_local, "past", None)
    if con is None:
        if not PAST.exists():
            return None
        con = _local.past = sqlite3.connect(f"file:{PAST}?mode=ro", uri=True, check_same_thread=False)  # fmt: skip
    if not c.fits():
        return None
    key = lambda t, call, ev: (iso(call[ev])[11:16], t["toc"], t["headcode"])  # noqa: E731
    r = c.a["rid"]
    day = f"{r[:4]}-{r[4:6]}-{r[6:8]}"
    return H.past_change(con, c.ca["tpl"], key(c.a, c.ca, "arr"), key(c.z, c.cz, "dep"), c.need, day)  # fmt: skip


def model_forecast(t: dict, call: dict, now: int) -> dict | None:
    """The arrival model's newest answer for this stop, unless what the train has reported since
    then puts it outside the range the model gave."""
    try:
        items = predictions(t, now)["items"]
    except HTTPException:  # no scored ledger: the live reports still give a range
        return None
    p = next((x for x in items if x["destination"] == call["crs"]), None)
    if p is None:
        return None
    lo, hi = (datetime.fromisoformat(x).timestamp() for x in p["range80"])
    told = call["arr_est"]
    return p if told is None or lo - 60 <= told <= hi + 60 else None


@lru_cache(maxsize=1)
def turns() -> U.Turns | None:
    return U.Turns() if U.TURNS.exists() else None


def turn(t: dict, now: int) -> dict | None:
    """The trip this train's vehicle makes first, for a train that has not started, and the group
    of past trains it belongs to (cell) when that trip is too late and the feed has not said so."""
    first = next((c for c in t["calls"] if c["dep"] is not None), None)
    if first is None or first["arr"] is not None or first["dep_actual"] is not None:
        return None
    if first["cancelled"] or turns() is None or not 0 <= first["dep"] - now <= U.MAX_LEAD * 60:
        return None
    rid = board().previous(t["rid"], first["tpl"], now - now % CACHE_S)
    prev = known_train(rid, now) if rid else None
    if prev is None:
        return None
    back = next((c for c in reversed(prev["calls"]) if c["tpl"] == first["tpl"] and c["arr"] is not None), None)  # fmt: skip
    if back is None or back["cancelled"] or back["arr"] > first["dep"]:
        return None
    short = U.short_by(best(back, "arr"), first["dep"], back["arr"])
    quiet = best(first, "dep") - first["dep"] < U.QUIET_MIN * 60 and not first["dep_delayed"]
    lead = (first["dep"] - now) / 60
    return {"prev": prev, "back": back, "first": first, "short": short, "quiet": quiet, "lead": lead,
            "cell": turns().read(lead, short) if quiet else None}  # fmt: skip


def turn_out(t: dict, now: int) -> dict | None:
    """The early warning as the pages show it: only for a train whose vehicle will be late."""
    w = turn(t, now)
    if w is None or w["short"] < U.SHORTS[1]:
        return None
    a, c = w["back"], w["cell"]
    out = {"headcode": w["prev"]["headcode"], "rid": w["prev"]["rid"], "from": w["prev"]["calls"][0]["name"],
           "at": w["first"]["name"], "arrival": stop_state(a, "arr"), "departure": stop_state(w["first"], "dep"),
           "boards_say_late": not w["quiet"], "chance_late_5": None}  # fmt: skip
    if c:
        out |= {"chance_late_5": round(c["late_5"], 2), "chance_cancelled": round(c["cancelled"], 2),
                "usually_late_min": round(c["q"][3]), "others_late_5": round(turns().usual(w["lead"])["late_5"], 2),
                "seen": c["n"]}  # fmt: skip
    return out


def ends_at(t: dict, call: dict, now: int):
    """When a train gets to a stop (epoch seconds at past.LEVELS)."""
    if call["arr_actual"] is not None:
        return [call["arr_actual"]] * len(H.LEVELS)
    if (w := turn(t, now)) is not None and w["cell"]:
        on_time = spread().quantiles(call["arr"], call["arr"], w["first"]["dep"], call["dep"] is None, now)  # fmt: skip
        return U.carry(w["cell"]["q"], on_time, now)
    if (p := model_forecast(t, call, now)) is not None:
        lo, mid, hi = (datetime.fromisoformat(x).timestamp() for x in (p["range80"][0], p["likely"], p["range80"][1]))  # fmt: skip
        a, z = (mid - lo) / 2, (hi - mid) / 2  # the model gives three points; fill in between
        q = (lo - a, lo, mid - a, mid, mid + z, hi, hi + 2 * z)
        return [max(x, now) for x in q]
    start = next(c["dep"] for c in t["calls"] if c["dep"] is not None)
    return spread().quantiles(best(call, "arr"), call["arr"], start, call["dep"] is None, now)


def arrival_view(t: dict, call: dict, now: int) -> dict | None:
    """The forecast for one stop as the pages show it."""
    if call["cancelled"] or call["arr_actual"] is not None:
        return None
    w = turn(t, now)
    if not (w and w["cell"]) and (p := model_forecast(t, call, now)) is not None:
        return p
    v = trip_out(J.Trip([(1.0, ends_at(t, call, now))]), call["arr"])
    return {"destination": call["crs"], "likely": v["likely"], "range80": v["range80"], "p_15_late": v["p_15_late"],
            "scored_at": iso(now), "minutes_before_arrival": max(0, (best(call, "arr") - now) // 60), "uncertain": False}  # fmt: skip


def later_changes(c: Change, d: str, now: int) -> list[Change]:
    """The next trains for somebody who misses this one, in order of departure."""
    lo, out = c.cz["dep"] + 1, []
    for t, x, y in trains_between(c.hub, d, lo, lo + LATER_S, now):
        if t["rid"] not in (c.a["rid"], c.z["rid"]) and not (x["cancelled"] or y["cancelled"]):
            out.append(Change(c.a, c.ca, t, x, c.hub, c.start, y))
    out = sorted(out, key=lambda x: (x.finish["arr"], x.cz["dep"]))[:MAX_LATER]
    return sorted(out, key=lambda x: x.cz["dep"])


def whole_trip(
    c: Change, got: dict, later: list[tuple[Change, dict]], now: int, ahead: bool = False
) -> J.Trip | None:
    """When the journey ends, counting the trains after this one if the change is missed. With
    `ahead`, a change too far off for the model gets its chance from how arrivals usually spread."""

    def chance(x: Change, g: dict) -> float | None:
        p = g["chance_of_making_it"]
        return P.paper_chance(sys.modules[__name__], x, now) if p is None and ahead and g["first_score_at"] else p  # fmt: skip

    p = chance(c, got)
    if p is None or c.finish is None:
        return None
    legs = [(c, p)] + [(x, chance(x, g) or 0.0) for x, g in later]
    w = J.onward_weights([q for _, q in legs], [best(x.finish, "arr") for x, _ in legs])
    parts = [(k, ends_at(x.z, x.finish, now)) for k, (x, _) in zip(w, legs, strict=True) if k > 0]
    return J.Trip(parts) if parts else None


def trip_out(t: J.Trip | None, plan: int) -> dict | None:
    """A trip for the page. An end nobody can put a time to is null."""
    if t is None:
        return None
    return {
        "likely": iso(t.at(0.5)),
        "range80": [iso(t.at(0.1)), iso(t.at(0.9))],
        "p_15_late": round(max(0.0, 1 - t.by(plan + J.LATE_S - 1)), 3),
        "planned": iso(plan),
    }


def options_for(
    o: str, d: str, now: int, at: str | None = None, minutes: int = 120, ahead: bool = False
) -> list[dict]:
    """Every journey that can still be caught, with when it ends. Times are epoch seconds."""
    out = []
    for t, a, z in find_trains(o, d, at, minutes, now, 16):
        gone = bool(a["cancelled"] or z["cancelled"])
        trip = None if gone else J.Trip([(1.0, ends_at(t, z, now))])
        out.append({"kind": "direct", "id": t["rid"], "tocs": [t["toc"]], "start": a, "finish": z, "hub": None,
                    "chance": None, "cancelled": gone, "trip": trip, "past": None})  # fmt: skip
    both = find_changes(o, d, at, minutes, now)[0][:6]
    later = [later_changes(c, d, now) for c, _ in both]
    said = iter(judge([x for xs in later for x in xs], now))
    for (c, g), xs in zip(both, later, strict=True):
        trip = whole_trip(c, g, [(x, next(said)) for x in xs], now, ahead)
        out.append({"kind": "change", "id": f"{c.a['rid']}-{c.z['rid']}-{c.hub}", "tocs": [c.a["toc"], c.z["toc"]],
                    "start": c.start, "finish": c.finish, "hub": c.hub, "chance": g["chance_of_making_it"],
                    "cancelled": bool(g["off"]), "trip": trip, "past": past_days(c)})  # fmt: skip
    for x in out:
        x["likely"] = x["trip"].at(0.5) if x["trip"] else None if x["cancelled"] else best(x["finish"], "arr")  # fmt: skip
        x["late"] = x["trip"].at(0.9) if x["trip"] else None
        x["leaves"] = best(x["start"], "dep")
    return out


def ticket_rule() -> dict:
    rule = J.acceptance()
    return {"url": rule["source_url"], "checked": str(rule["checked"])}


def option_out(x: dict, lost: dict | None) -> dict:
    ids = x["id"].split("-")
    notes = [J.ticket_note(lost, t, x["start"]["dep"]) for t in x["tocs"]]
    order = {"ask": 0, "check": 1, "accepted": 2}
    return {
        "kind": x["kind"], "id": x["id"], "rids": ids[:2] if x["hub"] else ids[:1],
        "hub": {"crs": x["hub"], "name": board().station_name(x["hub"])} if x["hub"] else None,
        "operators": [operator(t) for t in x["tocs"]], "departure": stop_state(x["start"], "dep"),
        "arrival": stop_state(x["finish"], "arr"), "chance_of_making_it": x["chance"],
        "cancelled": x["cancelled"], "trip": trip_out(x["trip"], x["finish"]["arr"]), "past": x["past"],
        "ticket": min(notes, key=lambda n: order[n["code"]]),
    }  # fmt: skip


@app.get("/api/options")
def options(
    origin: str = Query(alias="from", pattern=CRS),
    dest: str = Query(alias="to", pattern=CRS),
    mine: str | None = Query(None, pattern=RID_OR_CHANGE),
) -> dict:
    """What can still be caught from here, soonest arrival first, and for somebody already set on
    one of them whether to stay with it, switch, or what to take when it is cancelled."""
    now = clock().now()
    o, d = stations_asked(origin, dest)
    me, lost, waiting, at, minutes = None, None, True, None, 120
    if mine:
        me = _mine(mine, o, d, now)
        waiting = me["start"]["dep_actual"] is None  # once it has left there is nothing to swap
        if me["cancelled"]:
            lost = {"dep": me["lost_dep"]}
            # every train the ticket rule covers: two hours either side of the lost one
            side = J.acceptance()["hours"] * 3600
            if me["lost_dep"] - side > now:
                at, minutes = iso(me["lost_dep"] - side)[:16], 2 * side // 60
            else:
                minutes = min(240, max(120, (me["lost_dep"] + side - now) // 60))
    found = options_for(o, d, now, at, minutes)
    # one that starts on the same first train is not another choice at this station
    first = mine.split("-")[0] if mine else None
    others = [x for x in found if not x["cancelled"] and x["id"].split("-")[0] != first]
    # one whose end nobody can put a time to is still a way there, and goes last
    others.sort(key=lambda x: (x["likely"] is None, x["likely"] or 0, -x["start"]["dep"]))
    said = J.advise(me, others) if me and waiting else None
    return {
        "from": {"crs": o, "name": board().station_name(o)},
        "to": {"crs": d, "name": board().station_name(d)},
        "mine": option_out(me, None) if me else None,
        "advice": said and {"say": said["say"], "pick": said["pick"] and option_out(said["pick"], lost)},
        "others": [option_out(x, lost) for x in others[:6]],
        "cancelled_trains": sum(x["cancelled"] for x in found),
        "ticket_rule": ticket_rule(),
        "freshness": freshness(now),
    }  # fmt: skip


def _mine(ident: str, o: str, d: str, now: int) -> dict:
    """A journey that a search no longer returns, because it has left or is cancelled."""
    part = ident.upper().split("-")
    a = known_train(part[0], now)
    z = known_train(part[1], now) if len(part) > 1 else a
    if a is None or z is None:
        raise HTTPException(404, "One of the trains is not known at this time.")

    def call(t: dict, crs: str, ev: str, after: int = -1) -> dict:
        x = next((c for c in t["calls"] if c["crs"] == crs and c[ev] is not None and c["seq"] > after), None)  # fmt: skip
        if x is None:
            raise HTTPException(422, f"That train doesn't call at {board().station_name(crs)}.")
        return x

    start = call(a, o, "dep")
    if z is a:
        end = call(a, d, "arr", start["seq"])
        gone = bool(start["cancelled"] or end["cancelled"])
        trip = None if gone else J.Trip([(1.0, ends_at(a, end, now))])
        base = {"kind": "direct", "hub": None, "tocs": [a["toc"]], "chance": None, "past": None,
                "lost_dep": start["dep"]}  # fmt: skip
    else:
        hub = part[2]
        ca, cz = call(a, hub, "arr", start["seq"]), call(z, hub, "dep")
        end = call(z, d, "arr", cz["seq"])
        c = Change(a, ca, z, cz, hub, start, end)
        later = later_changes(c, d, now)
        g, *rest = judge([c, *later], now)
        gone, trip = g["off"], whole_trip(c, g, list(zip(later, rest, strict=True)), now)
        base = {"kind": "change", "hub": hub, "tocs": [a["toc"], z["toc"]],
                "chance": g["chance_of_making_it"], "past": past_days(c),
                "lost_dep": (start if start["cancelled"] or ca["cancelled"] else cz)["dep"]}  # fmt: skip
    return {**base, "id": ident, "start": start, "finish": end, "cancelled": gone, "trip": trip,
            "likely": trip.at(0.5) if trip else None, "late": trip.at(0.9) if trip else None}  # fmt: skip


@app.get("/api/by")
def by(
    origin: str = Query(alias="from", pattern=CRS),
    dest: str = Query(alias="to", pattern=CRS),
    deadline: str = Query(alias="by", pattern=r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$"),
    sure: int = Query(90, ge=50, le=95),
) -> dict:
    """The latest journey that still gets there by a time, with the chance asked for."""
    now = clock().now()
    o, d = stations_asked(origin, dest)
    end = uk_time(deadline)
    window(deadline, 10, now)  # refuses a day with no timetable
    if end <= now:
        raise HTTPException(422, "That time has passed. Choose a later one.")
    got = P.arrive_by(sys.modules[__name__], o, d, end, now, sure / 100)

    def show(x: dict | None) -> dict | None:
        if x is None:
            return None
        trains = [known_train(r, now) for r in x["id"].split("-")[:2]]
        said = {"chance_in_time": round(x["by"], 3), "chance_cancelled": round(x["off"], 3)}
        return {**option_out(x, None), **said, "warning": next((w for t in trains[: 1 + bool(x["hub"])] if (w := turn_out(t, now))), None)}  # fmt: skip

    return {
        "from": {"crs": o, "name": board().station_name(o)}, "to": {"crs": d, "name": board().station_name(d)},
        "by": iso(end), "sure": sure, "pick": show(got["pick"]), "safest": show(got["safest"]),
        "later": [show(x) for x in got["later"]], "earlier": [show(x) for x in got["earlier"]],
        "freshness": freshness(now),
    }  # fmt: skip


def hm(text: str | None) -> str:
    return text[11:16] if text else ""


def alert_words(a: dict, to: str) -> dict:
    """What an alert says, the same on the page and on a closed phone."""
    x, at = a["pick"], a["board"]

    def soonest(s: dict) -> str:
        return hm(s["actual"] or s["expected"] or s["planned"])

    if a["code"] == "unlikely":
        then = a["then"]
        more = (f"If you miss it, the next one leaves at {soonest(then['departure'])} and gets in at {soonest(then['arrival'])}."
                if then else "We can't see a later train within 2 hours, so ask staff.")  # fmt: skip
        return {"title": "You'll probably miss your change", "body": f"Still try for it. {more}"}
    if x is None:
        title = "You've missed your change" if a["code"] == "missed" else "Your train is cancelled"
        return {
            "title": title,
            "body": "We can't find another way within 2 hours. Ask station staff.",
        }
    there = f"You should reach {to} at about {hm((x['trip'] or {}).get('likely')) or soonest(x['arrival'])}"
    plat = at and at["departure"]["platform"]
    get_it = (
        at
        and f"Get the {soonest(at['departure'])} from {at['at']}{f', platform {plat}' if plat else ''}"
    )
    if a["code"] == "switch":
        n = a["sooner_min"]
        return {"title": "Change of plan: another way is sooner",
                "body": f"{get_it or 'Stay on this train to the end'}. {there}, {n} minute{'' if n == 1 else 's'} sooner."}  # fmt: skip
    title = (
        "Your second train has gone" if a["code"] == "missed" else "Cancelled: take this instead"
    )
    return {"title": title, "body": f"{get_it or 'Stay on this train'}. {there}."}


@app.get("/api/watch")
def watch(
    mine: str = Query(pattern=RID_OR_CHANGE),
    origin: str = Query(alias="from", pattern=CRS),
    dest: str = Query(alias="to", pattern=CRS),
) -> dict:
    """The journey somebody follows: where they are, what comes next and whether to change plan."""
    now = clock().now()
    o, d = stations_asked(origin, dest)
    w = P.watch(sys.modules[__name__], mine, o, d, now)
    me, board_at, a = w["me"], w["board"], w["alert"]
    plan = trip_out(me["trip"], me["finish"]["arr"])
    alert = None
    if a:
        pick = a["pick"]
        leaves = pick and (pick.get("at_hub") or pick["start"])
        alert = {
            "code": a["code"], "from": a["from"] or w["from"], "pick": pick and option_out(pick, {"dep": me["lost_dep"]} if me["cancelled"] else None),
            "board": pick and {"at": leaves["name"], "departure": stop_state(leaves, "dep")} if pick and (pick["hub"] or w["stage"] != "riding") else None,
            "then": {"departure": stop_state(a["then"].cz, "dep"), "arrival": stop_state(a["then"].finish, "arr")} if a.get("then") else None,
            "sooner_min": round((me["likely"] - pick["likely"]) / 60) if pick and me["likely"] else None,
        }  # fmt: skip
    if alert:
        alert |= {
            "key": f"{a['code']} {pick['id'] if pick else ''}".strip(),
            "words": alert_words(alert, board().station_name(d)),
        }
    return {
        "stage": w["stage"], "mine": w["mine"], "from": {"crs": w["from"], "name": board().station_name(w["from"])},
        "to": {"crs": d, "name": board().station_name(d)},
        "plan": option_out(me, None), "trip": plan, "train": {"operator": operator(w["train"]["toc"]), "to": w["train"]["calls"][-1]["name"], "rid": w["train"]["rid"], "why": G.why(w["train"])},
        "board": {"at": board_at["name"], "departure": stop_state(board_at, "dep")},
        "next": {"at": w["next"]["name"], "arrival": stop_state(w["next"], "arr")} if w.get("next") else None,
        "then": {"at": w["then"]["name"], "departure": stop_state(w["then"], "dep")} if w.get("then") else None,
        "arrival": stop_state(me["finish"], "arr"), "warning": turn_out(w["train"], now) if w["stage"] in ("waiting", "changing") else None,
        "alert": alert, "freshness": freshness(now),
    }  # fmt: skip


@app.get("/api/claim")
def claim(
    mine: str = Query(pattern=RID_OR_CHANGE),
    origin: str = Query(alias="from", pattern=CRS),
    dest: str = Query(alias="to", pattern=CRS),
) -> dict:
    """What a delay claim needs: how late the journey ended, whose delay it was and what that
    company's own rules say. Nothing about the passenger is asked for or kept."""
    now = clock().now()
    o, d = stations_asked(origin, dest)
    me = _mine(mine, o, d, now)
    part = mine.upper().split("-")
    trains = [known_train(r, now) for r in part[:2]]
    toc, plan, act, how = me["tocs"][0], me["finish"]["arr"], me["finish"]["arr_actual"], "planned"
    if me["kind"] == "change":
        ca = next(c for c in trains[0]["calls"] if c["crs"] == part[2] and c["arr"] is not None)
        cz = next(c for c in trains[1]["calls"] if c["crs"] == part[2] and c["dep"] is not None)
        need = (
            official_minutes(part[2], *me["tocs"]) or 0
        ) * 60  # a claim goes by the official one
        ready = None if ca["arr_actual"] is None else ca["arr_actual"] + need
        made = ready is not None and cz["dep_actual"] is not None and ready <= cz["dep_actual"]
        if made:
            toc = me["tocs"][1]
        elif ready is not None and (cz["dep_actual"] is not None or cz["cancelled"]):
            how, act = "next_train", None
            toc = me["tocs"][1] if cz["cancelled"] else toc
            c = Change(trains[0], ca, trains[1], cz, part[2], me["start"], me["finish"])
            nexts = [x for x in later_changes(c, d, now) if x.cz["dep_actual"] is not None and x.cz["dep_actual"] >= ready]  # fmt: skip
            got = [x.finish["arr_actual"] for x in nexts if x.finish["arr_actual"] is not None]
            act = min(got, default=None)
        else:
            act = None
    late = None if act is None else max(0, (act - plan) // 60)
    return {
        "from": board().station_name(o), "to": board().station_name(d),
        "travel_day": iso(me["start"]["dep"])[:10], "planned_departure": iso(me["start"]["dep"]),
        "planned_arrival": iso(plan), "actual_arrival": iso(act), "late_min": late,
        "counted_on": how, "cancelled": me["cancelled"],
        "p_15_late": None if act is not None or not me["trip"] else trip_out(me["trip"], plan)["p_15_late"],
        "trains": [{"operator": operator(t["toc"]), "toc": t["toc"], "headcode": t["headcode"]} for t in trains],
        "rule": J.claim_rule(toc, operator(toc), late), "freshness": freshness(now),
    }  # fmt: skip


class Page(BaseModel):
    """What the person is looking at when they ask."""

    mine: str | None = Field(None, pattern=RID_OR_CHANGE)
    origin: str | None = Field(None, alias="from", pattern=CRS)
    dest: str | None = Field(None, alias="to", pattern=CRS)


class Ticket(BaseModel):
    """A demo ticket, sent from the browser that keeps it."""

    mine: str | None = Field(None, pattern=RID_OR_CHANGE)  # none: a way back, no train chosen
    origin: str = Field(alias="from", pattern=CRS)
    dest: str = Field(alias="to", pattern=CRS)
    dep: str | None = Field(None, pattern=r"^\d{2}:\d{2}$")
    type: Literal["single", "return"]
    price: float | None = Field(None, gt=0, le=2000)
    ref: str | None = Field(None, pattern=r"^[A-Z0-9]{6}$")
    part: Literal["out", "back"] | None = None
    current: bool = False  # the one being used now, or next
    opens: date | None = None
    until: date | None = None

    @model_validator(mode="after")
    def train_or_days(self):
        if (self.mine and self.dep) or (self.opens and self.until and not self.mine):
            return self
        raise ValueError("A ticket has a train, or the days it is good for.")


class Question(BaseModel):
    text: str = Field(min_length=2, max_length=300)
    page: Page = Page()
    tickets: list[Ticket] = Field([], max_length=8)
    again: str | None = Field(None, max_length=12)  # what was asked, when we asked which ticket
    after: int | None = Field(None, ge=0, le=4_000_000_000)  # from the last answer
    extra: int = Field(0, ge=0, le=MOST_EXTRA)  # minutes wanted on top at each change


@lru_cache(maxsize=2)
def _stations(path: Path, n: int) -> tuple[dict, ...]:
    return tuple(dict(r) for r in board().con.execute("SELECT crs, name FROM stations"))


def all_stations() -> tuple[dict, ...]:
    # a new board can take the old one's place
    return _stations(BOARD, board().con.execute("SELECT count(*) FROM stations").fetchone()[0])


@app.post("/api/ask")
def ask(q: Question) -> dict:
    """A typed question, answered from the train data. The text is not kept or logged."""
    EXTRA.set(q.extra)
    page = q.page.model_dump(by_alias=True)
    page = {k: v.upper() if v else None for k, v in page.items()}
    tickets = [t.model_dump(by_alias=True) for t in q.tickets]
    tickets = [{**t, **{k: t[k] and t[k].upper() for k in ("mine", "from", "to")}} for t in tickets]
    return K.answer(sys.modules[__name__], q.text, page, tickets, q.again, q.after)


# ---- a demo ticket on the day

LEG = r"^\d{15}\.[A-Za-z]{3}\.[A-Za-z]{3}$"
SAME_TRAIN_S = 600  # a train booked weeks ahead can be moved a few minutes


@app.get("/api/ticket")
def ticket(leg: Annotated[list[str], Query(min_length=1, max_length=8)]) -> dict:
    """Where each train or bus of a ticket is now, with the stops between getting on and off."""
    now, out = clock().now(), []
    for text in leg:
        if not re.fullmatch(LEG, text):
            raise HTTPException(422, "Something in that link isn't right. Start a new search.")
        rid, a, z = text.upper().split(".")
        t = known_train(rid, now)
        calls = [c for c in board().bus(rid, now) if c["crs"]] if t is None else t["calls"]
        i = next((k for k, c in enumerate(calls) if c["crs"] == a and c["dep"] is not None), None)
        j = next((k for k, c in enumerate(calls) if i is not None and k > i and c["crs"] == z and c["arr"] is not None), None)  # fmt: skip
        if j is None:
            raise HTTPException(404, "One of the trains is not known at this time.")
        name = lambda c: board().station_name(c["crs"]) if c["crs"] else c["name"] or c["tpl"]  # noqa: E731,E501  # fmt: skip
        base = {"rid": rid, "from": {"crs": a, "name": name(calls[i])}, "to": {"crs": z, "name": name(calls[j])}, "bus": t is None, "how": None}  # fmt: skip
        if t is None:  # a bus sends no live times
            side = lambda c, ev: None if c[ev] is None else {"planned": iso(c[ev]), "expected": None, "actual": None, "late_min": None, "status": "cancelled" if c["cancelled"] else "scheduled", "platform": None}  # noqa: E731,E501  # fmt: skip
            toc, why, coaches, number = calls[0]["toc"], None, None, None
        else:
            side = lambda c, ev: None if c[ev] is None else stop_state(c, ev)  # noqa: E731
            toc, why, coaches, number = t["toc"], G.why(t), calls[i]["coaches"], t["headcode"]
        gone = bool(calls[i]["cancelled"] or calls[j]["cancelled"])
        out.append({
            **base, "toc": toc, "operator": operator(toc), "number": number, "why": why, "cancelled": gone, "coaches": coaches, "headed": name(calls[-1]),
            "departure": side(calls[i], "dep"), "arrival": side(calls[j], "arr"),
            "stops": [{"name": name(c), "arrival": side(c, "arr"), "departure": side(c, "dep")} for c in calls[i : j + 1]],
        })  # fmt: skip
    return {"legs": out, "freshness": freshness(now)}


@app.get("/api/ticket/find")
def ticket_find(
    dep: str = Query(pattern=r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}"),
    origin: str = Query(alias="from", pattern=CRS),
    dest: str = Query(alias="to", pattern=CRS),
    is_bus: bool = Query(False, alias="bus"),
) -> dict:
    """The real train behind one that was booked on an earlier day, once that day is loaded."""
    now = clock().now()
    o, d = stations_asked(origin, dest)
    at = uk_time(dep[:16])
    lo, hi = at - SAME_TRAIN_S, at + SAME_TRAIN_S
    if is_bus:
        found = [(abs(x["dep"] - at), x["rid"]) for x in board().buses(o, d, lo, hi, now)]
    else:
        found = []
        for rid in board().candidates(o, "dep", lo, hi, now, dest=d):
            calls = (known_train(rid, now) or {"calls": []})["calls"]
            a = next((c for c in calls if c["crs"] == o and c["dep"] is not None), None)
            if a and any(c["crs"] == d and c["arr"] is not None and c["seq"] > a["seq"] for c in calls):  # fmt: skip
                found.append((abs(a["dep"] - at), rid))
    row = board().con.execute("SELECT v FROM meta WHERE k = 'board'").fetchone()
    loaded = dep[:10] in json.loads(row[0])["days"]
    return {"rid": min(found)[1] if found else None, "loaded": loaded}


@app.get("/api/refund-rule")
def refund_rule(
    toc: str = Query(pattern=r"^[A-Za-z]{2}$"), late: int | None = Query(None, ge=0, le=1440)
) -> dict:
    """What a company's own rules pay for a delay of this length."""
    return J.claim_rule(toc.upper(), operator(toc.upper()), late)


@app.get("/api/ran-late")
def ran_late() -> dict:
    """Trains that have just arrived late, to try a demo ticket on."""
    now = clock().now()
    return {"trains": T.ran_late(sys.modules[__name__], now), "freshness": freshness(now)}


@app.get("/api/scorecard")
def scorecard() -> dict:
    """How the stated chances turned out, from the run that is being served."""
    if not SCORECARD.exists():
        raise HTTPException(503, "The scorecard has not been built.")
    card = json.loads(SCORECARD.read_text())
    if card["run_id"] != scorer().run_id:
        raise HTTPException(503, "The scorecard belongs to another version of the model.")
    return card


N.add(app, sys.modules[__name__])
Y.add(app, sys.modules[__name__])
W.add(app)
last_trains = G.add(app, sys.modules[__name__])

# last, so that it never hides an /api path
app.mount("/", StaticFiles(directory=STATIC, html=True), name="site")

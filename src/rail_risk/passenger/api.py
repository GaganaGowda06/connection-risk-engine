# ruff: noqa: E501
"""The passenger API: what the website calls.

It joins the train board (every station, minute by minute) with the frozen models' ledger. Both
are cut at the clock's `now`, so a replayed day behaves like a live one. Every time is returned as
UK local time with its offset. A number the models did not produce is never filled in: it is null
with the reason.
"""

import json
import os
import sqlite3
import sys
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi import Path as UrlPath
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from rail_risk.config import load_routes
from rail_risk.ingest.mct import MCT_FILE, load_mct_table, mct_lookup
from rail_risk.passenger import ask as K
from rail_risk.passenger import journeys as J
from rail_risk.passenger import pages as G
from rail_risk.passenger import past as H
from rail_risk.passenger import planner as P
from rail_risk.passenger import push as N
from rail_risk.passenger import turns as U
from rail_risk.passenger.board import Board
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
FIRST_HORIZON_MIN = 60
LATER_S = 2 * 3600  # how far past the second train to look for the next ones
MAX_LATER, MAX_SOONER = 3, 4
SAFER_BY = 0.1  # suggest an earlier first train when it adds at least this much
LOOK_BACK_S = 2 * 3600  # a train planned this long ago may still be about to leave
TIMETABLE_AFTER_S = 45 * 60  # a day's timetable starts to come in about an hour after midnight
OVERDUE_S = 300  # past its expected time by this much with no report, a train may have gone
PER_MINUTE = int(
    os.environ.get("RAIL_REQUESTS_PER_MINUTE", "300")
)  # from one address; 0 is no limit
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

app = FastAPI(title="Passenger API", version="1.0")
_local = threading.local()


_asked: dict = {"minute": 0, "by": {}}


def too_many(address: str) -> bool:
    """Counts requests per address in the current minute, in this process. Behind a proxy every
    visitor has the proxy's address, so the limit belongs there and is switched off here."""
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
        r = await call_next(request)
    r.headers["Cache-Control"] = "no-store" if request.url.path.startswith("/api/") else "no-cache"
    r.headers["X-Content-Type-Options"] = "nosniff"
    r.headers["Referrer-Policy"] = "no-referrer"
    if not request.url.path.startswith("/docs"):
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
                hit = held[BOARD, rid] = board().train(rid, at)
    return hit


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
        "now": iso(now),
        "last_message": iso(last),
        "data_age_min": age,
        "stale": stale,
        "stale_reason": reason if stale else None,
        "partial": partial(now),
    }


def partial(now: int) -> bool:
    """A live board that began after today's timetable came in the night knows only some trains."""
    row = board().con.execute("SELECT v FROM meta WHERE k = 'since'").fetchone()
    if row is None:
        return False  # recorded days are whole
    midnight = datetime.fromtimestamp(now, LONDON).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    return float(row[0]) > midnight.timestamp() + TIMETABLE_AFTER_S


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
            "coaches": c["coaches"],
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
        "model_runs": {"arrival": AR.ARRIVAL_RUN, "connection": scorer().run_id},
        "connection_hubs": [{"crs": h, "name": board().station_name(h)} for h in scorer().hubs],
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


def window(at: str | None, minutes: int, now: int) -> tuple[int, int, int]:
    """Where a search starts and ends, and the earliest planned departure it has to look at."""
    lo = uk_time(at) if at else now
    row = board().con.execute("SELECT v FROM meta WHERE k = 'board'").fetchone()
    days = [datetime.fromisoformat(d).replace(tzinfo=LONDON) for d in json.loads(row[0])["days"]]
    if not days[0].timestamp() <= lo < (days[-1] + timedelta(days=1)).timestamp():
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
                "stops": sum(a["seq"] < c["seq"] < z["seq"] for c in t["calls"]),
                "coaches": a["coaches"],
                "why": G.why(t),
                "record": G.record(sys.modules[__name__], t, z),
            }
            for t, a, z in found
        ],
        "freshness": freshness(now),
    }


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
    now = clock().now()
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
    others.sort(key=lambda x: (x["likely"], -x["start"]["dep"]))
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
        need = (minutes_needed(part[2], *me["tocs"]) or 0) * 60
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
        "trains": [{"operator": operator(t["toc"]), "headcode": t["headcode"]} for t in trains],
        "rule": J.claim_rule(toc, operator(toc), late), "freshness": freshness(now),
    }  # fmt: skip


class Page(BaseModel):
    """What the person is looking at when they ask."""

    mine: str | None = Field(None, pattern=RID_OR_CHANGE)
    origin: str | None = Field(None, alias="from", pattern=CRS)
    dest: str | None = Field(None, alias="to", pattern=CRS)


class Question(BaseModel):
    text: str = Field(min_length=2, max_length=300)
    page: Page = Page()


@lru_cache(maxsize=2)
def _stations(path: Path, n: int) -> tuple[dict, ...]:
    return tuple(dict(r) for r in board().con.execute("SELECT crs, name FROM stations"))


def all_stations() -> tuple[dict, ...]:
    # a new board can take the old one's place
    return _stations(BOARD, board().con.execute("SELECT count(*) FROM stations").fetchone()[0])


@app.post("/api/ask")
def ask(q: Question) -> dict:
    """A typed question, answered from the train data. The text is not kept or logged."""
    page = q.page.model_dump(by_alias=True)
    page = {k: v.upper() if v else None for k, v in page.items()}
    return K.answer(sys.modules[__name__], q.text, page)


@app.get("/api/scorecard")
def scorecard() -> dict:
    """How the stated chances turned out, from the run that is being served."""
    if not SCORECARD.exists():
        raise HTTPException(503, "The scorecard has not been built.")
    card = json.loads(SCORECARD.read_text())
    if card["run_id"] != scorer().run_id:
        raise HTTPException(503, "The scorecard belongs to another version of the model.")
    return card


G.add(app, sys.modules[__name__])
N.add(app, sys.modules[__name__])

# last, so that it never hides an /api path
app.mount("/", StaticFiles(directory=STATIC, html=True), name="site")

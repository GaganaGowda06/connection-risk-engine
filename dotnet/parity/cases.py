# ruff: noqa: E501
"""Cases shared by live_parity.py and record_fixtures.py.

A case is a ledger (the committed sample, optionally damaged with SQL, or an empty one) and a list
of requests. Python is driven in process through the service's own FastAPI app. Nothing here
computes an answer: answers always come from a running service.
"""

import copy
import json
import shutil
import sqlite3
from pathlib import Path

from rail_risk.serving import app as A
from rail_risk.serving import provenance as PV
from rail_risk.serving import state as S

SAMPLE = Path("data/sample/state_oot/state.sqlite")
RID, OUT = "202610176700683", "202610176742156"

# Number forms sent to both services for limit and window_min (divergence 10).
INT_FORMS = ["5", "5.0", " 5", "5 ", "+5", "05", "5_0", "5.00", "1_0", "5.5", "1e1", "0x5",
             "５", "", "5.", ".5", "-5", "0", "True"]  # fmt: skip

# SQL that damages a copy of the sample ledger. json_set and json_remove run in both SQLite builds.
EDITS = {
    "run_mismatch": [
        "update meta set v=json_set(v,'$.runs.pmiss_model','00000000000000000000000000000000') where k='provenance'"
    ],
    "missing_mct": ["delete from meta where k='provenance'"],
    "no_runs_recorded": ["update meta set v=json_remove(v,'$.runs') where k='provenance'"],
    "stale_feed": [
        "update meta set v=json_set(v,'$.last_minute',json_extract(v,'$.last_minute')-180) "
        "where k='fresh'"
    ],
}


def req(rid_, method, path, params=None, body=None, raw=None, light=False):
    r = {"id": rid_, "method": method, "path": path}
    if params:
        r["params"] = {k: str(v) for k, v in params.items()}
    if body is not None:
        r["body"] = body
    if raw is not None:
        r["raw_body"] = raw
    if light:
        r["light"] = True
    return r


def _sample_keys():
    con = sqlite3.connect(f"file:{SAMPLE}?mode=ro", uri=True)
    rids = [r[0] for r in con.execute("select distinct rid from arrival order by rid")]
    pairs = con.execute(
        "select distinct in_rid, out_rid from pair order by in_rid, out_rid"
    ).fetchall()
    first = {
        h: con.execute("select min(plan_arr_in) from pair where hub=?", (h,)).fetchone()[0][:16]
        for h in ("BHM", "MAN", "BRI")
    }
    con.close()
    return rids, pairs, first


def damaged_requests():
    rids, _, first = _sample_keys()
    return [
        req("health", "GET", "/health"),
        req("risk", "POST", "/risk", body={"rid": rids[0]}),
        req("connection", "POST", "/connection", body={"in_rid": RID, "out_rid": OUT}),
        req("inbound", "GET", "/inbound", {"hub": "BHM", "at": first["BHM"]}),
        req("services", "GET", "/services",
            {"origin": "BHM", "dest": "EUS", "near": "2026-10-17T19:55", "by": "arr", "window_min": 60}),
    ]  # fmt: skip


def bad_requests():
    near = "2026-10-17T18:15"
    return [
        req("bad rid", "POST", "/risk", body={"rid": "not-a-rid"}),
        req("rid as number", "POST", "/risk", body={"rid": 202610158700587}),
        req("no rid", "POST", "/risk", body={}),
        req("body is a list", "POST", "/risk", raw="[]"),
        req("body is not json", "POST", "/risk", raw="not json"),
        req("rid with newline", "POST", "/risk", body={"rid": "202610158700587\n"}),
        req("short rids", "POST", "/connection", body={"in_rid": "1", "out_rid": "2"}),
        req("one rid missing", "POST", "/connection", body={"in_rid": RID}),
        req("bad hub", "GET", "/inbound", {"hub": "XYZ"}),
        req("no hub", "GET", "/inbound"),
        req("limit 0", "GET", "/inbound", {"hub": "BHM", "limit": 0}),
        req("limit 501", "GET", "/inbound", {"hub": "BHM", "limit": 501}),
        req("limit word", "GET", "/inbound", {"hub": "BHM", "limit": "x"}),
        req("bad at", "GET", "/inbound", {"hub": "BHM", "at": "yesterday"}),
        req("services no origin or dest", "GET", "/services", {"near": near}),
        req("services no near", "GET", "/services", {"origin": "BHM"}),
        req("services bad code", "GET", "/services", {"origin": "BHMX", "near": near}),
        req("services bad by", "GET", "/services", {"origin": "BHM", "near": near, "by": "x"}),
        req("services window 0", "GET", "/services", {"origin": "BHM", "near": near, "window_min": 0}),
        req("services window 181", "GET", "/services", {"origin": "BHM", "near": near, "window_min": 181}),
        req("services limit 51", "GET", "/services", {"origin": "BHM", "near": near, "limit": 51}),
        req("services two problems", "GET", "/services", {"origin": "BH", "near": "x", "by": "z"}),
        req("unknown service", "POST", "/risk", body={"rid": "202610010000001"}),
        req("unknown pair", "POST", "/connection", body={"in_rid": "202610010000001", "out_rid": "202610010000002"}),
    ]  # fmt: skip


def int_form_requests():
    near = "2026-10-17T18:15"
    out = []
    for f in INT_FORMS:
        out.append(
            req(
                f"services limit {f!r}",
                "GET",
                "/services",
                {"origin": "BHM", "near": near, "limit": f},
                light=True,
            )
        )
        out.append(
            req(
                f"services window {f!r}",
                "GET",
                "/services",
                {"origin": "BHM", "near": near, "window_min": f},
                light=True,
            )
        )
        out.append(
            req(
                f"inbound limit {f!r}",
                "GET",
                "/inbound",
                {"hub": "BHM", "at": "2026-10-17T18:30", "limit": f},
                light=True,
            )
        )
    return out  # fmt: skip


def sample_requests():
    """A representative set for the recorded fixtures."""
    rids, pairs, first = _sample_keys()
    out = [req("health", "GET", "/health")]
    out += [req(f"risk {r}", "POST", "/risk", body={"rid": r}) for r in rids[:3]]
    out += [
        req(f"connection {i}|{o}", "POST", "/connection", body={"in_rid": i, "out_rid": o})
        for i, o in pairs[:3]
    ]
    out += [
        req(f"connection {RID}|{OUT}", "POST", "/connection", body={"in_rid": RID, "out_rid": OUT})
    ]
    for hub, at in first.items():
        out.append(
            req(f"inbound {hub} at first arrival", "GET", "/inbound", {"hub": hub, "at": at})
        )
        out.append(
            req(f"inbound {hub} limit 3", "GET", "/inbound", {"hub": hub, "at": at, "limit": 3})
        )
    out += [
        req("inbound at the ledger clock", "GET", "/inbound", {"hub": "BHM"}),
        req("inbound at a quiet time", "GET", "/inbound", {"hub": "BHM", "at": "2030-01-01T00:00"}),
        req("inbound at with a space", "GET", "/inbound", {"hub": "MAN", "at": "2026-10-17 18:20"}),
    ]  # fmt: skip
    queries = [
        {"origin": "BHM", "dest": "EUS", "near": "2026-10-17T19:55", "by": "arr", "window_min": 60},
        {
            "origin": "bhm",
            "dest": "eus",
            "near": "2026-10-17 19:55",
            "by": "dep",
            "window_min": 90,
            "limit": 50,
        },
        {"origin": "BHM", "near": "2026-10-17T18:30", "by": "dep", "window_min": 90, "limit": 50},
        {"dest": "BHM", "near": "2026-10-17T18:30", "by": "arr", "window_min": 90, "limit": 50},
        {"origin": "MAN", "near": "2026-10-17T18:30", "window_min": 20, "limit": 5},
        {"origin": "ZZZ", "near": "2026-10-17T18:15"},
    ]
    out += [req(f"services {i}", "GET", "/services", q) for i, q in enumerate(queries)]
    return out + bad_requests() + int_form_requests()


def sweep_requests():
    """Everything the sample ledger can answer, for the live comparison only (not recorded)."""
    rids, pairs, first = _sample_keys()
    out = [req("health", "GET", "/health")]
    out += [req(f"risk {r}", "POST", "/risk", body={"rid": r}) for r in rids]
    out += [
        req(f"connection {i}|{o}", "POST", "/connection", body={"in_rid": i, "out_rid": o})
        for i, o in pairs
    ]
    for hub in ("BHM", "MAN", "BRI"):
        out.append(req(f"inbound {hub}", "GET", "/inbound", {"hub": hub}))
        for at in (
            "2026-10-17T18:00",
            "2026-10-17T18:30",
            "2026-10-17T18:45",
            "2026-10-17T19:00",
            "2026-10-17 18:20",
        ):
            out.append(req(f"inbound {hub} {at}", "GET", "/inbound", {"hub": hub, "at": at}))
        out.append(
            req(
                f"inbound {hub} limit 3",
                "GET",
                "/inbound",
                {"hub": hub, "limit": 3, "at": "2026-10-17T18:30"},
            )
        )
    for o, d in [
        ("BHM", "EUS"),
        ("bhm", "eus"),
        ("MAN", None),
        (None, "BHM"),
        ("BRI", "CDF"),
        ("GLC", "EUS"),
        ("XXX", "YYY"),
    ]:
        for by in ("dep", "arr"):
            for near in ("2026-10-17T18:30", "2026-10-17T19:55", "2026-10-17 18:10"):
                p = {"near": near, "by": by, "window_min": 90, "limit": 50}
                if o:
                    p["origin"] = o
                if d:
                    p["dest"] = d
                out.append(req(f"services {o} {d} {by} {near}", "GET", "/services", p))
    return out + bad_requests() + int_form_requests()  # fmt: skip


def cases(kind):
    """The ledgers and requests. kind is 'recorded' (a representative set) or 'sweep'."""
    first = sample_requests() if kind == "recorded" else sweep_requests()
    out = [{"name": "sample", "ledger": "sample", "edits": [], "requests": first}]
    for name, edits in EDITS.items():
        out.append(
            {"name": name, "ledger": "sample", "edits": edits, "requests": damaged_requests()}
        )
    out.append({"name": "empty_ledger", "ledger": "empty", "edits": [], "requests": [
        req("health", "GET", "/health"),
        req("risk", "POST", "/risk", body={"rid": "202610010000001"}),
        req("inbound", "GET", "/inbound", {"hub": "BHM"}),
        req("services", "GET", "/services", {"origin": "BHM", "near": "2026-10-17T18:15"}),
    ]})  # fmt: skip
    return out


# ---- running a case against Python -------------------------------------------------------------


def make_ledger(case, directory: Path) -> None:
    """Write the case's ledger as directory/state.sqlite (the sample plus its SQL edits)."""
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "state.sqlite"
    if case["ledger"] == "sample":
        shutil.copy(SAMPLE, path)
        con = sqlite3.connect(path)
        for sql in case["edits"]:
            con.execute(sql)
        con.commit()
        con.close()


def point_python_at(directory: Path) -> None:
    """Switch the in-process Python service to another ledger and drop every cache."""
    A.STATE_DIR = directory
    A._LOCAL = type(A._LOCAL)()
    A._FRESH_CACHE.clear()
    S._SERVICE_CACHE.clear()
    PV.MCT_TABLE = Path("/nonexistent/mct.csv")  # as the Python tests do: no CSV fallback
    PV._TABLE_CACHE.clear()


def call_python(client, r):
    kw = {}
    if r.get("params"):
        kw["params"] = r["params"]
    if "body" in r:
        kw["json"] = r["body"]
    if "raw_body" in r:
        kw["content"] = r["raw_body"]
        kw["headers"] = {"content-type": "application/json"}
    resp = client.request(r["method"], r["path"], **kw)
    return resp.status_code, resp.json()


# ---- the common shape both sides are compared in -------------------------------------------------


def rejected(detail):
    """Which inputs a 422 rejected, as dotted names, ignoring message text."""
    if isinstance(detail, str):
        return detail
    return sorted({".".join(str(p) for p in d["loc"] if isinstance(p, str)) for d in detail})


def normalise(status, body, request):
    """The comparable form of an answer. 422 keeps the rejected inputs, not the wording."""
    if status == 422:
        return {"status": 422, "rejected": rejected(body["detail"])}
    if request.get("light"):
        n = len(body.get("arrivals", body.get("services", []))) if status == 200 else None
        return (
            {"status": status, "query": body.get("query"), "n": n}
            if status == 200
            else {"status": status}
        )
    body = copy.deepcopy(body)
    if request["path"] == "/health":
        body.pop("uptime_s", None)
    return {"status": status, "body": body}


def diff(a, b, path="$"):
    """First difference between two JSON values. Numbers compare by value, key order is ignored."""
    if isinstance(a, dict) and isinstance(b, dict):
        if set(a) != set(b):
            return f"{path}: keys {sorted(set(a) ^ set(b))[:4]}"
        for k in a:
            d = diff(a[k], b[k], f"{path}.{k}")
            if d:
                return d
        return None
    if isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            return f"{path}: length {len(a)} against {len(b)}"
        for i, (x, y) in enumerate(zip(a, b, strict=True)):
            d = diff(x, y, f"{path}[{i}]")
            if d:
                return d
        return None
    if isinstance(a, bool) or isinstance(b, bool) or a is None or b is None:
        return None if a is b or (a == b and type(a) is type(b)) else f"{path}: {a!r} against {b!r}"
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return None if float(a) == float(b) else f"{path}: {a!r} against {b!r}"
    return None if a == b else f"{path}: {str(a)[:60]!r} against {str(b)[:60]!r}"


def dump(obj):
    return json.dumps(obj, indent=1, ensure_ascii=False) + "\n"

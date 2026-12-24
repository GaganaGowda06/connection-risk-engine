#!/usr/bin/env python3
# ruff: noqa: E501, S311, S603, S608
"""Check the replayed day against the raw Darwin tables, then under load and after a kill.

    uv run python scripts/passenger_break_it.py

1. For random trains and minutes, the board must equal an independent query of the raw messages
   stamped at or before that minute. 2. Forecast ranges against what happened that day (a sanity
   check on a validation day, not a result). 3. Load. 4. Kill the server and compare the answers.
Writes reports/passenger/checks.json.
"""

import json
import random
import signal
import sqlite3
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

import duckdb
import httpx

from rail_risk.passenger.board import Board
from rail_risk.passenger.clock import parse_utc

BOARD = Path("data/interim/passenger/board.sqlite")
LEDGER = Path("data/interim/serve/state_demo/state.sqlite")
RAW = "data/interim/pport/{}/service_date=2026-10-08/*.parquet"
PORT, URL = 8021, "http://127.0.0.1:8021"
FIELDS = ("actual", "est", "plat")


def raw_parity(n: int = 150) -> dict:
    rng = random.Random(8)
    b = Board(BOARD)
    con = duckdb.connect()
    con.execute("SET TimeZone='UTC'; SET memory_limit='3GB'; SET threads=4")
    rids = [
        r[0] for r in b.con.execute("SELECT DISTINCT rid FROM trains WHERE rid LIKE '20261008%'")
    ]
    lo, hi = parse_utc("2026-10-08T05:00"), parse_utc("2026-10-08T22:00")
    asks = {r: rng.randint(lo, hi) for r in rng.sample(sorted(rids), n)}
    con.execute("CREATE TEMP TABLE q (rid VARCHAR, now BIGINT)")
    con.executemany("INSERT INTO q VALUES (?, ?)", list(asks.items()))
    rows = con.execute(
        f"""SELECT u.rid, tpl, epoch(pt_arr)::BIGINT, epoch(pt_dep)::BIGINT, event,
              arg_max({{'a': CASE WHEN actual_removed THEN NULL ELSE epoch(actual)::BIGINT END,
                        'e': epoch(est)::BIGINT,
                        'p': CASE WHEN plat_suppressed OR suppressed THEN NULL ELSE plat END}},
                      message_time)
            FROM read_parquet('{RAW.format("stop_updates")}') u JOIN q ON q.rid = u.rid
            WHERE epoch(message_time) <= q.now AND event IN ('arr', 'dep') GROUP BY ALL"""
    ).fetchall()
    raw = {r[:5]: r[5] for r in rows}
    checked, wrong = 0, []
    for rid, now in asks.items():
        t = b.train(rid, now)
        for c in t["calls"] if t else []:
            for ev in ("arr", "dep"):
                want = raw.get((rid, c["tpl"], c["arr"], c["dep"], ev)) or dict.fromkeys("aep")
                got = [c[f"{ev}_{f}"] for f in FIELDS]
                checked += 1
                if got != [want["a"], want["e"], want["p"]]:
                    wrong.append([rid, now, c["tpl"], ev, got, list(want.values())])
    return {"trains": n, "stop_sides_checked": checked, "different": len(wrong), "first": wrong[:3]}


def day_sanity() -> dict:
    b, end = Board(BOARD), parse_utc("2026-10-09T01:00")
    led = sqlite3.connect(f"file:{LEDGER}?mode=ro", uri=True)
    out = {}
    for h in (15, 60):
        inside = total = 0
        for rid, route, plan, lo, hi in led.execute(
            "SELECT rid, route, pt_arr, final_lo, final_hi FROM arrival WHERE horizon_min = ? "
            "AND ssd = '2026-10-08'",
            (h,),
        ):
            t = b.train(rid, end)
            dest = route.split("-")[1].upper()
            act = [c["arr_actual"] for c in (t or {"calls": []})["calls"] if c["crs"] == dest]
            if act and act[-1]:
                late = (act[-1] - parse_utc(plan)) / 60
                total += 1
                inside += lo <= late <= hi
        out[f"range80_hit_{h}min"] = {"arrivals": total, "share": round(inside / total, 3)}
    return out


def changes_check() -> dict:
    """Every change offered at three times of day must be possible on paper, and its chance must
    be the ledger's newest row scored by then."""
    led = sqlite3.connect(f"file:{LEDGER}?mode=ro", uri=True)
    n = scored = 0
    wrong = []
    for at in ("07:30", "12:00", "17:10"):
        p = serve(f"2026-10-08T{at}")
        try:
            with httpx.Client(base_url=URL, timeout=30) as c:
                for o, d in (
                    ("AST", "EUS"),
                    ("CDF", "MAN"),
                    ("SHF", "EXD"),
                    ("WVH", "RDG"),
                    ("LDS", "BTH"),
                ):
                    r = c.get("/api/changes", params={"from": o, "to": d, "limit": 20}).json()
                    now = datetime.fromisoformat(r["freshness"]["now"]).astimezone(UTC)
                    for x in r["changes"]:
                        n += 1
                        row = led.execute(
                            "SELECT p_final FROM pair WHERE in_rid=? AND out_rid=? AND hub=? AND snap_time<=? "
                            "ORDER BY snap_time DESC LIMIT 1",
                            (
                                x["inbound_rid"],
                                x["outbound_rid"],
                                x["hub"]["crs"],
                                f"{now:%Y-%m-%d %H:%M:%S}",
                            ),
                        ).fetchone()
                        got = x["chance_of_making_it"]
                        scored += got is not None
                        left = x["outbound"]["status"] == "departed"
                        same = got == round(1 - row[0], 3) if row and not left else got is None
                        if not (same and x["minutes_needed"] <= x["planned_gap_min"] <= 60):
                            wrong.append([o, d, x["inbound_rid"], x["outbound_rid"]])
        finally:
            p.kill()
            p.wait()
    return {"offered": n, "with_a_chance": scored, "wrong": len(wrong), "first": wrong[:3]}


def serve(at: str) -> subprocess.Popen:
    p = subprocess.Popen(
        [sys.executable, "-m", "rail_risk.passenger.run", "--at", at, "--port", str(PORT)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    for _ in range(100):
        try:
            if httpx.get(f"{URL}/api/status").status_code == 200:
                return p
        except httpx.HTTPError:
            time.sleep(0.2)
    p.kill()
    raise RuntimeError("the server did not start")


def answers(c: httpx.Client) -> list:
    r = c.get("/api/trains", params={"from": "BHM", "at": "2026-10-08T07:00"}).json()["trains"]
    trains = [c.get(f"/api/train/{t['rid']}").json() for t in r[:10]]
    return [[t["calls"][0], t["prediction"]] for t in trains]


def load_and_kill() -> dict:
    p = serve("2026-10-08T07:30")
    try:
        with httpx.Client(base_url=URL, timeout=20) as c:
            before = answers(c)
        places = ["BHM", "MAN", "EUS", "YRK", "GLC", "BRI", "LDS", "RDG"]
        stop = time.time() + 10

        def user(i: int) -> list:
            took = []
            with httpx.Client(base_url=URL, timeout=20) as c:
                while time.time() < stop:
                    t = time.perf_counter()
                    # what one search on the site asks for
                    q = {"from": places[(i + len(took)) % 8], "to": places[(i + 3) % 8]}
                    q["to"] = "CBG" if q["to"] == q["from"] else q["to"]
                    path = "/api/changes" if len(took) % 2 else "/api/trains"
                    r = c.get(path, params=q)
                    took.append((time.perf_counter() - t, r.status_code))
            return took

        with ThreadPoolExecutor(8) as ex:
            got = [x for u in ex.map(user, range(8)) for x in u]
        ms = sorted(t * 1000 for t, _ in got)
        load = {"requests": len(got), "errors": sum(s != 200 for _, s in got),
                "per_second": round(len(got) / 10), "p95_ms": round(ms[int(0.95 * len(ms))], 1)}  # fmt: skip
        p.send_signal(signal.SIGKILL)
        p.wait()
        t0 = time.monotonic()
        p = serve("2026-10-08T07:30")
        back = round(time.monotonic() - t0, 1)
        with httpx.Client(base_url=URL, timeout=20) as c:
            same = answers(c) == before
        return {"load_one_worker_8_users": load, "restart_s": back, "same_answers_after_kill": same}
    finally:
        p.kill()


def main() -> int:
    res = {
        "raw_parity": raw_parity(),
        "day_sanity_not_a_result": day_sanity(),
        "changes": changes_check(),
        **load_and_kill(),
    }
    out = Path("reports/passenger/checks.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(res, indent=1) + "\n")
    print(json.dumps(res, indent=1))
    ok = (
        not res["raw_parity"]["different"]
        and not res["changes"]["wrong"]
        and res["same_answers_after_kill"]
    )
    return int(not ok or res["load_one_worker_8_users"]["errors"] > 0)


if __name__ == "__main__":
    raise SystemExit(main())

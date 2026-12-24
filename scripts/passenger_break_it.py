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
import os
import random
import signal
import sqlite3
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import duckdb
import httpx
import numpy as np
import pandas as pd

from rail_risk.connections import baseline as BL
from rail_risk.connections.data import flag_groups, labelled
from rail_risk.evaluation import _bin_stats
from rail_risk.passenger.board import Board
from rail_risk.passenger.clock import parse_utc
from rail_risk.passenger.score import Scorer, rows

BOARD = Path("data/interim/passenger/board.sqlite")
LEDGER = Path("data/interim/serve/state_demo/state.sqlite")
GUARD = Path("reports/serving/guard_v2.json")
MODELS = Path("data/interim/passenger/models")
RUN = json.loads(Path("reports/passenger/model.json").read_text())["run_id"]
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


INPUTS = ["gap", "slack_min", "horizon_min", "in_through", "out_through", "in_arr_late_s",
          "in_fc_late_s", "in_last_late_s", "in_last_age_s", "in_cancel_known", "out_dep_late_s",
          "out_fc_late_s", "out_arr_late_s", "out_arr_actual", "out_last_late_s", "out_last_age_s",
          "out_cancel_known", "cong_recent_n", "cong_recent_late_min", "cong_cancel_n",
          "cong_sched_n"]  # fmt: skip


def live_model(n: int = 1500) -> dict:
    """The chance worked out on demand: its inputs against the training code's at the fitted lead
    times, then its accuracy at random minutes in between, on trains and stations never seen."""
    b, sc = Board(BOARD), Scorer(next(MODELS.glob(f"{RUN}.joblib")), GUARD)
    d = pd.read_parquet(
        "data/interim/passenger/pairs/validation/service_date=2026-10-08/part.parquet"
    )
    d = labelled(flag_groups(d, sc.config))
    tc = pd.read_parquet("data/interim/ref/tiploc_crs.parquet").dropna(subset=["crs"])
    places = {k: list(g["tiploc"]) for k, g in tc.groupby("crs")}

    def ask(r, now: int):
        for tpl in places[r.hub]:
            q = {
                "in_rid": r.in_rid,
                "out_rid": r.out_rid,
                "hub": r.hub,
                "tpl": tpl,
                "mct_min": r.mct_min,
            }
            x = rows(b, [q], now)
            if len(x) and x["plan_arr_in"][0] == int(r.plan_arr_in.timestamp()):
                return x
        return None

    wrong = []
    for r in d.sample(n, random_state=11).itertuples():
        x = ask(r, int(r.snap_time.timestamp()))
        if x is None:
            wrong.append([r.in_rid, r.out_rid, "not found"])
            continue
        for c in INPUTS:
            u, v = float(getattr(r, c)), float(x[c][0])
            if not (np.isnan(u) and np.isnan(v)) and not abs(u - v) < 1e-3:
                wrong.append([r.in_rid, r.out_rid, c, u, v])
    new = d[d["held_group"] | d["hub"].isin(sc.config["held_hubs"])]
    new = new.drop_duplicates(["in_rid", "out_rid", "hub"])
    lead = np.random.default_rng(11).integers(6, 180, len(new))
    got, miss = [], []
    for r, h in zip(new.itertuples(), lead, strict=True):
        if h in sc.config["horizons"]:
            continue
        x = ask(r, int(r.plan_dep_out.timestamp()) - int(h) * 60)
        if x is not None and np.isnan(x["out_dep_late_s"][0]) and np.isnan(x["in_arr_late_s"][0]):
            got.append(x)
            miss.append(r.miss)
    x, y = pd.concat(got, ignore_index=True), np.array(miss)
    pred, bar = sc.predict(x)["p_model"].to_numpy(), BL.predict(sc.bar, x)
    brier, ece, _ = _bin_stats(pred, y, 10)
    return {
        "inputs_checked": n * len(INPUTS), "inputs_different": len(wrong), "first": wrong[:3],
        "between_fitted_times_one_day": {
            "n": len(y), "missed": round(float(y.mean()), 4), "said": round(float(pred.mean()), 4),
            "brier": round(brier, 4), "simple_rule_brier": round(float(np.mean((bar - y) ** 2)), 4),
            "ece": round(ece, 4)},
    }  # fmt: skip


def changes_check() -> dict:
    """Every change offered at three times of day must be possible on paper, and the change page
    must say the same as the list."""
    n = scored = advice = 0
    wrong, took = [], []
    for at in ("07:30", "12:00", "17:10"):
        p = serve(f"2026-10-08T{at}", "0.001")  # the clock all but stands still
        try:
            with httpx.Client(base_url=URL, timeout=30) as c:
                for o, d in (("AST", "EUS"), ("CDF", "MAN"), ("SHF", "EXD"), ("WVH", "RDG"),
                             ("LDS", "BTH"), ("HGT", "NCL"), ("PNZ", "INV"), ("NRW", "GLC")):  # fmt: skip
                    t0 = time.perf_counter()
                    r = c.get("/api/changes", params={"from": o, "to": d, "limit": 20}).json()
                    took.append(time.perf_counter() - t0)
                    for x in r["changes"]:
                        n += 1
                        scored += x["chance_of_making_it"] is not None
                        q = {"inbound": x["inbound_rid"], "outbound": x["outbound_rid"],
                             "hub": x["hub"]["crs"], "from": o, "to": d}  # fmt: skip
                        t0 = time.perf_counter()
                        y = c.get("/api/change", params=q).json()
                        took.append(time.perf_counter() - t0)
                        advice += bool(y["if_missed"])
                        same = y["chance_of_making_it"] == x["chance_of_making_it"]
                        if not (same and x["minutes_needed"] <= x["planned_gap_min"] <= 60):
                            wrong.append([o, d, x["inbound_rid"], x["outbound_rid"]])
        finally:
            p.kill()
            p.wait()
    return {"offered": n, "with_a_chance": scored, "with_a_next_train": advice, "wrong": len(wrong),
            "first": wrong[:3], "slowest_ms": round(1000 * max(took))}  # fmt: skip


def serve(at: str, speed: str = "1") -> subprocess.Popen:
    env = {**os.environ, "RAIL_REQUESTS_PER_MINUTE": "0"}  # the load test is one address
    p = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "rail_risk.passenger.run",
            "--at",
            at,
            "--speed",
            speed,
            "--port",
            str(PORT),
        ],
        env=env,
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
        "live_model": live_model(),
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
        and not res["live_model"]["inputs_different"]
        and res["same_answers_after_kill"]
    )
    return int(not ok or res["load_one_worker_8_users"]["errors"] > 0)


if __name__ == "__main__":
    raise SystemExit(main())

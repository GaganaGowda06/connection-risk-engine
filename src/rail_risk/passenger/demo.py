# ruff: noqa: E501
"""Run the passenger site with made-up trains, so it works from a fresh clone.

    uv run python -m rail_risk.passenger.demo

Real rail data may not be put in this repository. This writes one invented day in the same shape
(stations are real, every train, delay and change time is made up), builds the board from it and
serves the committed change model over it. Every page says the trains are made up. The chances come
from the real model, but on invented trains they mean nothing.
"""

import argparse
import os
import random
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

DAY = date(2026, 10, 8)
START, END = "2026-10-08T05:00", "2026-10-08T21:00"
STATIONS = {
    "AST": "Aston", "BHM": "Birmingham New Street", "BRI": "Bristol Temple Meads",
    "CDF": "Cardiff Central", "CRE": "Crewe", "EUS": "London Euston", "HGT": "Harrogate",
    "LDS": "Leeds", "MAN": "Manchester Piccadilly", "NCL": "Newcastle", "RDG": "Reading",
    "YRK": "York",
}  # fmt: skip
# operator, minutes past the hour, stations with the minutes between them; each also runs back
LINES = [
    ("LM", (12, 42), [("AST", 0), ("BHM", 9)]),
    ("VT", (10, 30, 50), [("BHM", 0), ("EUS", 82)]),
    ("VT", (15, 55), [("MAN", 0), ("CRE", 30), ("EUS", 100)]),
    ("XC", (0, 30), [("BRI", 0), ("BHM", 85), ("MAN", 92)]),
    ("XC", (3,), [("RDG", 0), ("BHM", 95), ("LDS", 118), ("YRK", 26), ("NCL", 60)]),
    ("AW", (20,), [("CDF", 0), ("CRE", 160), ("MAN", 42)]),
    ("GW", (8, 38), [("CDF", 0), ("BRI", 48)]),
    ("NT", (5, 35), [("HGT", 0), ("LDS", 36)]),
    ("NT", (25,), [("HGT", 0), ("YRK", 38)]),
    ("TP", (13, 43), [("MAN", 0), ("LDS", 56), ("YRK", 27), ("NCL", 62)]),
]
TIMES = ["message_time", "pt_arr", "pt_dep", "est", "actual", "wt_arr", "wt_dep", "wt_pass"]


def trains(rng: random.Random):
    """(rid, operator, [(station, arrival, departure)]) for the invented day."""
    n = 0
    for toc, minutes, stops in LINES:
        back = [(c, m) for (c, _), m in zip(stops[::-1], [0, *(m for _, m in stops[:0:-1])], strict=True)]  # fmt: skip
        for way, shift in ((stops, 0), (back, 7)):
            for hour in range(5, 21):
                for minute in minutes:
                    t = datetime(DAY.year, DAY.month, DAY.day, hour, tzinfo=UTC)
                    t += timedelta(minutes=minute + shift)
                    calls = []
                    for k, (crs, run) in enumerate(way):
                        t += timedelta(minutes=run)
                        leave = t + timedelta(minutes=0 if k in (0, len(way) - 1) else 4)
                        calls.append((crs, t if k else None, leave if k < len(way) - 1 else None))
                        t = leave
                    n += 1
                    yield f"{DAY:%Y%m%d}{n:07d}", toc, calls


def write_day(root: Path, seed: int = 8) -> None:
    """The three parsed Darwin tables, the station list and a change-time file."""
    rng = random.Random(seed)  # noqa: S311
    night = datetime(DAY.year, DAY.month, DAY.day, 2, tzinfo=UTC)
    schedules, points, updates = [], [], []
    for rid, toc, calls in trains(rng):
        cancel = rng.random() < 0.02
        first = calls[0][2]
        told = first - timedelta(minutes=rng.randint(20, 90))
        for at, gone in [(night, False), (told, True)] if cancel else [(night, False)]:
            schedules.append({"rid": rid, "toc": toc, "train_id": "0X00", "train_cat": "XX",
                              "is_passenger": True, "is_active": True, "deleted": False,
                              "cancel_reason": None, "message_time": at})  # fmt: skip
            points += [{"rid": rid, "seq": k, "tpl": f"DEMO{c}", "pt_arr": a, "pt_dep": d,
                        "cancelled": gone, "message_time": at}
                       for k, (c, a, d) in enumerate(calls)]  # fmt: skip
        if cancel:
            continue
        late = max(0.0, rng.expovariate(1 / 2) - 1)
        plats = {c: str(rng.randint(1, 9)) for c, _, _ in calls}
        done = first - timedelta(minutes=30)
        for k, (crs, arr, dep) in enumerate(calls):
            for ev, plan in (("arr", arr), ("dep", dep)):
                if plan is None:
                    continue
                late = max(
                    0.0, late + rng.gauss(0.1, 1.2) + (rng.random() < 0.02) * rng.uniform(5, 40)
                )
                act = plan + timedelta(minutes=round(late))
                base = {"rid": rid, "delayed": False, "plat_suppressed": False, "suppressed": False,
                        "actual_removed": False, "wt_arr": None, "wt_dep": None, "wt_pass": None,
                        "loc_late_reason": None, "ts_late_reason": None, "length": None}  # fmt: skip
                # what is ahead is expected as late as the train was at its last report
                for c2, a2, d2 in calls[k:]:
                    for e2, p2 in (("arr", a2), ("dep", d2)):
                        if p2 is None or (c2 == crs and (ev, e2) == ("dep", "arr")):
                            continue
                        here = c2 == crs and e2 == ev
                        updates.append({**base, "tpl": f"DEMO{c2}", "event": e2, "pt_arr": a2, "pt_dep": d2,
                                        "est": None if here else p2 + timedelta(minutes=round(late)),
                                        "actual": act if here else None, "plat": plats[c2],
                                        "message_time": act + timedelta(seconds=20)})  # fmt: skip
                if k == 0:
                    updates.append({**base, "tpl": f"DEMO{crs}", "event": ev, "pt_arr": arr, "pt_dep": dep,
                                    "est": plan, "actual": None, "plat": plats[crs], "message_time": done})  # fmt: skip
    for name, rows in (
        ("schedules", schedules),
        ("schedule_points", points),
        ("stop_updates", updates),
    ):
        df = pd.DataFrame(rows).assign(split="train_pool")
        for c in df.columns.intersection(TIMES):
            df[c] = pd.to_datetime(df[c], utc=True).astype("datetime64[us, UTC]")
        d = root / name / f"service_date={DAY}"
        d.mkdir(parents=True, exist_ok=True)
        pq.write_table(pa.Table.from_pandas(df, preserve_index=False), d / "demo.parquet")
    crs = list(STATIONS)
    pq.write_table(pa.table({
        "tiploc": [f"DEMO{c}" for c in crs], "crs": crs, "station_name": list(STATIONS.values()),
        "naptan_name": pa.nulls(len(crs), pa.string()),
    }), root / "stations.parquet")  # fmt: skip
    pd.DataFrame({
        "crs": crs, "arr_toc": "*", "dep_toc": "*", "minutes": 10, "source_file": "made up",
        "source_seq": "0", "generated_date": str(DAY),
    }).to_csv(root / "mct.csv", index=False)  # fmt: skip


def main() -> None:
    from rail_risk.passenger import run
    from rail_risk.passenger.board import build

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--dir", type=Path, default=Path("data/interim/passenger/demo"))
    ap.add_argument("--at", default="2026-10-08T07:30")
    ap.add_argument("--port", default="8020")
    ap.add_argument("--host", default="127.0.0.1")
    a = ap.parse_args()
    write_day(a.dir)
    build(a.dir, [DAY], a.dir / "board.sqlite", a.dir / "stations.parquet", 1)
    os.environ.update(
        RAIL_BOARD=str(a.dir / "board.sqlite"),
        RAIL_MCT=str(a.dir / "mct.csv"),
        RAIL_LEDGER="",
        RAIL_PAST=str(a.dir / "no-past-days.sqlite"),
        RAIL_PLATFORMS=str(a.dir / "no-platforms.sqlite"),
        RAIL_CHANGE_MODELS="data/sample/passenger",
        RAIL_CHANGE_CARD="data/sample/passenger/model.json",
        RAIL_DEMO="1",
    )
    print(f"Made-up trains, on http://localhost:{a.port}", flush=True)
    sys.argv = ["run", "--start", START, "--end", END, "--at", a.at, "--port", a.port, "--host", a.host]  # fmt: skip
    run.main()


if __name__ == "__main__":
    main()

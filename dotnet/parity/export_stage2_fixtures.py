"""Write what the Python service computes from the committed sample ledger, for the C# tests.

Run from the repository root: uv run python dotnet/parity/export_stage2_fixtures.py

It reads data/sample/state_oot/state.sqlite read-only and writes one JSON file under
dotnet/tests/RailRisk.Tests/fixtures/. The C# tests compare their own store and provenance output
with this file, so it is the Python side of the Stage 2 parity check.
"""

import json
import sqlite3
from pathlib import Path

import pandas as pd

from rail_risk.serving import app as A
from rail_risk.serving.state import SqliteStore

SAMPLE = Path("data/sample/state_oot/state.sqlite")
OUT = Path("dotnet/tests/RailRisk.Tests/fixtures/stage2_python.json")

RISK_COLS = [
    "horizon_min",
    "snap_time",
    "route",
    "point",
    "final_lo",
    "final_hi",
    "p_late_final",
    "stale",
    "stale_reason",
    "pt_arr",
]
PAIR_COLS = [
    "hub",
    "in_rid",
    "out_rid",
    "in_toc",
    "out_toc",
    "horizon_min",
    "snap_time",
    "plan_arr_in",
    "plan_dep_out",
    "slack_min",
    "mct_min",
    "nya",
    "p_final",
    "stale",
    "stale_reason",
]


def records(df: pd.DataFrame, cols: list[str]) -> list[dict]:
    return [{c: A._clean(getattr(r, c)) for c in cols} for r in df.itertuples()]


def main() -> None:
    raw = sqlite3.connect(f"file:{SAMPLE}?mode=ro", uri=True)
    rids = [r[0] for r in raw.execute("select distinct rid from arrival order by rid limit 3")]
    pairs = raw.execute(
        "select distinct in_rid, out_rid from pair order by in_rid, out_rid limit 3"
    ).fetchall()
    windows = {}
    for hub in ("BHM", "MAN", "BRI"):
        first = raw.execute("select min(plan_arr_in) from pair where hub=?", (hub,)).fetchone()[0]
        start = pd.Timestamp(first)
        windows[hub] = (
            start.strftime("%Y-%m-%d %H:%M:%S"),
            (start + pd.Timedelta(minutes=60)).strftime("%Y-%m-%d %H:%M:%S"),
        )
    raw.close()

    # Every value below comes from the service's own functions. The script only chooses inputs.
    A.STATE_DIR = SAMPLE.parent
    store = SqliteStore(SAMPLE, readonly=True)
    fresh = store.load_fresh()
    meta = A._meta(store)
    clock = meta["data_as_of"]
    flag_min = A._guard().flag_min
    table = store.service_table(str(clock))
    chk = A._chk(store, need_mct=True)

    def in_service_order(
        rows: pd.DataFrame, snaps: list[dict], extra: str, col: str
    ) -> pd.DataFrame:
        """Store rows in the order the endpoint returned them, and prove it: after ordering, each
        row's (time, extra) pair equals the endpoint's own snapshot at that position."""
        first = {}
        for i, x in enumerate(snaps):
            first.setdefault(x["scored_at"], i)
        ordered = rows.assign(_o=rows["snap_time"].map(first)).sort_values("_o", kind="stable")
        ours = list(zip(ordered["snap_time"], ordered[col], strict=True))
        theirs = [(x["scored_at"], x[extra]) for x in snaps]
        assert ours == theirs, (ours, theirs)
        return ordered

    out = {
        "note": "Python service output on the committed sample ledger, for the C# tests",
        "flag_min": flag_min,
        "clock": clock,
        "fresh": fresh,
        "freshness": meta,
        "check": chk,
        "provenance": {
            ep: A._prov(ep, chk, meta)
            for ep in ("health", "risk", "connection", "services", "inbound")
        },
        "risk": {
            rid: records(
                in_service_order(
                    store.risk(rid),
                    A.risk(A.RiskRequest(rid=rid))["snapshots"],
                    "route",
                    "route",
                ),
                RISK_COLS,
            )
            for rid in rids
        },
        "pair": {
            f"{i}|{o}": records(
                in_service_order(
                    store.pair(i, o),
                    A.connection(A.ConnectionRequest(in_rid=i, out_rid=o))["snapshots"],
                    "hub",
                    "hub",
                ),
                PAIR_COLS,
            )
            for i, o in pairs
        },
        "inbound": [
            {
                "hub": hub,
                "start": s,
                "end": e,
                "limit": 50,
                "rows": records(
                    store.inbound_summary(hub, s, e, 50),
                    ["in_rid", "plan_arr_in", "n", "p_final", "stale"],
                ),
            }
            for hub, (s, e) in windows.items()
        ],
        "service_table": records(
            table, ["rid", "toc", "origin", "dest", "sched_dep", "sched_arr", "has_risk"]
        ),
        "toc": {rid: store.service_toc(rid, str(clock)) for rid in rids},
        "services": [],
    }
    queries = [
        {
            "origin": "BHM",
            "dest": "EUS",
            "near": "2026-10-17T19:55",
            "by": "arr",
            "window_min": 60,
            "limit": 10,
        },
        {
            "origin": "BHM",
            "dest": None,
            "near": "2026-10-17T18:30",
            "by": "dep",
            "window_min": 90,
            "limit": 50,
        },
        {
            "origin": None,
            "dest": "BHM",
            "near": "2026-10-17T18:30",
            "by": "arr",
            "window_min": 90,
            "limit": 50,
        },
        {
            "origin": "MAN",
            "dest": None,
            "near": "2026-10-17T18:30",
            "by": "dep",
            "window_min": 20,
            "limit": 5,
        },
    ]
    for q in queries:
        rows = store.services(
            str(clock), q["origin"], q["dest"], q["near"], q["window_min"], q["by"], q["limit"]
        )
        out["services"].append(
            {
                "query": q,
                "rows": records(
                    rows, ["rid", "toc", "origin", "dest", "sched_dep", "sched_arr", "has_risk"]
                ),
            }
        )
    store.close()
    OUT.write_text(json.dumps(out, indent=1, ensure_ascii=False) + "\n")
    print(f"wrote {OUT} ({OUT.stat().st_size} bytes)")


if __name__ == "__main__":
    main()

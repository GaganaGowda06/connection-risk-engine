#!/usr/bin/env python3
"""How many trains on each held-out route also ran on a route that was trained on.

uv run python scripts/route_overlap.py    # writes reports/route_overlap.json

Counts trains only, on train and validation days (before 2026-10-10). Nothing is scored.
"""

import json
from pathlib import Path

import duckdb

from rail_risk.config import load_routes

SRC = "read_parquet('data/interim/stage3/features/service_date=*/*.parquet', union_by_name=1)"
OUT = Path("reports/route_overlap.json")


def main() -> None:
    held = [r.id for r in load_routes("config/routes.yaml").routes if r.held_out]
    con = duckdb.connect()
    con.execute(
        f"CREATE TEMP TABLE t AS SELECT DISTINCT route, rid FROM {SRC} "  # noqa: S608
        "WHERE rid < '20261010'"
    )
    rows = con.execute(
        "SELECT route, count(*), avg((rid IN (SELECT rid FROM t WHERE NOT list_contains(?, route)))"
        "::INT) FROM t WHERE list_contains(?, route) GROUP BY 1 ORDER BY 1",
        [held, held],
    ).fetchall()
    out = [{"route": r, "trains": n, "share_pct": round(100 * s, 1)} for r, n, s in rows]
    OUT.write_text(json.dumps(out, indent=1) + "\n")
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()

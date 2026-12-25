#!/usr/bin/env python3
# ruff: noqa: E501
"""Many people using the passenger site at once, at a fixed rate of requests.

    uv run python scripts/passenger_loadtest.py --site http://127.0.0.1:8031 --rate 50 --seconds 40

The rate is held whatever the site does, so a slow site shows as long waits, not as fewer visitors.
Searches are between places that a train joins in the next two hours, and nobody asks quite the
same thing. Exits with 1 when the slowest 5% pass 2 seconds (GOAL.md test 9) or anything fails.
"""

import argparse
import asyncio
import json
import sqlite3
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime

import httpx
import numpy as np

MIX = {"trains": 25, "options": 15, "train": 20, "change": 10, "watch": 10, "board": 10, "stations": 5, "network": 3, "usual": 2}  # fmt: skip
HUBS = ["BHM", "MAN", "LDS", "YRK", "CRE", "RDG", "PRE", "SHF"]


def pairs(board: str, now: int, rng, n: int = 400) -> list[tuple]:
    con = sqlite3.connect(f"file:{board}?mode=ro", uri=True)
    got = con.execute(
        "SELECT rid, crs, dep FROM visits WHERE dep BETWEEN ? AND ? AND seen < ? ORDER BY rid, dep LIMIT 60000",
        (now, now + 7200, now),
    ).fetchall()
    ways = [(a[0], a[1], z[1], a[2]) for a, z in zip(got, got[3:], strict=False) if a[0] == z[0] and a[1] != z[1]]  # fmt: skip
    return [ways[i] for i in rng.choice(len(ways), min(n, len(ways)), replace=False)]


async def run(site: str, board: str, rate: float, seconds: float, seed: int = 7) -> dict:
    rng = np.random.default_rng(seed)
    took, bad = defaultdict(list), Counter()
    names, share = list(MIX), np.array(list(MIX.values())) / sum(MIX.values())
    async with httpx.AsyncClient(base_url=site, timeout=15, limits=httpx.Limits(max_connections=400)) as c:  # fmt: skip
        s = (await c.get("/api/status")).json()
        now = int(datetime.fromisoformat(s["now"]).timestamp())
        ways = pairs(board, now, rng)
        # a train can be withdrawn after it was announced
        known = [(await c.get(f"/api/train/{w[0]}")).status_code == 200 for w in ways]
        ways = [w for w, k in zip(ways, known, strict=True) if k]
        changes = []
        for hub in HUBS:  # real changes to ask about
            r = await c.get("/api/options", params={"from": hub, "to": "EUS"})
            changes += [(o, hub) for o in r.json()["others"] if o["kind"] == "change"]
        assert changes, "no journey with a change was found"

        def ask(kind: str) -> tuple[str, dict]:
            rid, a, z, _ = ways[rng.integers(len(ways))]
            if kind in ("trains", "options", "usual"):
                return f"/api/{kind}", {"from": a, "to": z}
            if kind == "train":
                return f"/api/train/{rid}", {}
            if kind in ("change", "watch"):
                o, start = changes[rng.integers(len(changes))]
                ends = {"from": start, "to": "EUS"}
                if kind == "watch":
                    return "/api/watch", {"mine": o["id"], **ends}
                x, y = o["rids"]
                return "/api/change", {"inbound": x, "outbound": y, "hub": o["hub"]["crs"], **ends}
            if kind == "stations":
                return "/api/stations", {"q": a}
            if kind == "network":
                return "/api/network", {}
            return "/api/board", {"station": a}

        async def one(kind: str) -> None:
            url, params = ask(kind)
            name = url.split("/")[2]
            t = time.perf_counter()
            try:
                r = await c.get(url, params=params)
                if r.status_code >= 400:
                    bad[
                        f"{name} {r.status_code} {r.text[:120] if r.status_code == 422 else ''}"
                    ] += 1
            except httpx.HTTPError as e:
                bad[f"{name} {type(e).__name__}"] += 1
            took[name].append(time.perf_counter() - t)

        began, jobs = time.perf_counter(), []
        for i in range(int(rate * seconds)):
            await asyncio.sleep(max(0, began + i / rate - time.perf_counter()))
            jobs.append(asyncio.create_task(one(str(rng.choice(names, p=share)))))
        await asyncio.gather(*jobs)
    every = np.concatenate([np.array(v) for v in took.values()])
    p = lambda v: [round(float(x), 3) for x in np.percentile(v, (50, 95, 99))]  # noqa: E731
    return {"rate": rate, "asked": len(every), "failed": sum(bad.values()), "why": dict(bad.most_common(6)),
            "p50_p95_p99": p(every), "by_page": {k: [len(v), *p(v)] for k, v in sorted(took.items())}}  # fmt: skip


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--site", required=True)
    ap.add_argument("--board", default="data/interim/passenger/board.sqlite")
    ap.add_argument("--rate", type=float, default=50)
    ap.add_argument("--seconds", type=float, default=40)
    a = ap.parse_args()
    r = asyncio.run(run(a.site, a.board, a.rate, a.seconds))
    print(json.dumps(r, indent=1))
    return int(bool(r["failed"]) or r["p50_p95_p99"][1] > 2)


if __name__ == "__main__":
    sys.exit(main())

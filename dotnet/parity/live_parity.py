# ruff: noqa: E501
"""Send the same requests to the Python service and the C# service and compare the answers.

Run from the repository root, after `dotnet build dotnet/RailRisk.sln`:

    uv run python dotnet/parity/live_parity.py [--dll PATH] [--kind sweep|recorded]

Both services read the committed sample ledger, or a damaged copy of it for the break cases. Python
runs in process through its own FastAPI app. The C# service is started here as a separate process
on a free port, one per case. Answers are compared by value: key order and the text of a number do
not matter, `uptime_s` is left out, and a 422 is compared on which inputs it rejected, not on the
message. The one expected disagreement (a ledger file that does not exist) is checked as such.
Exit status is 1 when anything else differs.
"""

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import cases as C
from fastapi.testclient import TestClient

DLL = Path("dotnet/src/RailRisk.Api/bin/Debug/net10.0/RailRisk.Api.dll")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class CSharp:
    def __init__(self, dll: Path, state_dir: Path):
        self.port = free_port()
        self.base = f"http://127.0.0.1:{self.port}"
        env = {**os.environ, "RAIL_SERVE_STATE": str(state_dir), "ASPNETCORE_URLS": self.base,
               "RAIL_GUARD": "reports/serving/guard_v2.json", "DOTNET_CLI_TELEMETRY_OPTOUT": "1"}  # fmt: skip
        dotnet = shutil.which("dotnet") or sys.exit("dotnet is not on PATH")
        self.proc = subprocess.Popen(  # noqa: S603 (a local build of this repo, no outside input)
            [dotnet, str(dll)], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        for _ in range(100):
            try:
                urllib.request.urlopen(self.base + "/health", timeout=1)  # noqa: S310 (localhost http)
                break
            except urllib.error.HTTPError:
                break
            except OSError:
                time.sleep(0.2)
        else:
            raise RuntimeError("the C# service did not start")

    def call(self, r):
        url = self.base + r["path"]
        if r.get("params"):
            url += "?" + urllib.parse.urlencode(r["params"], quote_via=urllib.parse.quote)
        data = None
        if "body" in r:
            data = json.dumps(r["body"]).encode()
        if "raw_body" in r:
            data = r["raw_body"].encode()
        q = urllib.request.Request(  # noqa: S310 (localhost http)
            url, data=data, method=r["method"], headers={"content-type": "application/json"}
        )
        try:
            with urllib.request.urlopen(q, timeout=30) as resp:  # noqa: S310 (localhost http)
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def stop(self):
        self.proc.terminate()
        self.proc.wait(timeout=10)


def run_case(case, dll, workdir, results):
    directory = workdir / case["name"]
    C.make_ledger(case, directory)
    if case["ledger"] == "empty":  # the Python service writes its own empty ledger on first use
        C.point_python_at(directory)
        TestClient(C.A.app).get("/health")
    C.point_python_at(directory)
    py = TestClient(C.A.app)
    cs = CSharp(dll, directory)
    try:
        for r in case["requests"]:
            ps, pj = C.call_python(py, r)
            cs_, cj = cs.call(r)
            a, b = C.normalise(ps, pj, r), C.normalise(cs_, cj, r)
            d = None if a["status"] != b["status"] else C.diff(a, b)
            results.append(
                (
                    case["name"],
                    r["id"],
                    a["status"],
                    b["status"],
                    d
                    if a["status"] == b["status"]
                    else f"status {a['status']} against {b['status']}",
                )
            )
    finally:
        cs.stop()


def run_missing_ledger(dll, workdir, results):
    """Divergence 9: Python creates an empty ledger, the read-only port answers 503."""
    directory = workdir / "missing_ledger"
    directory.mkdir()
    cs = CSharp(dll, directory)
    try:
        cs_status, _ = cs.call(C.req("health", "GET", "/health"))
        C.point_python_at(directory)
        py_status, _ = C.call_python(TestClient(C.A.app), C.req("health", "GET", "/health"))
    finally:
        cs.stop()
    ok = (py_status, cs_status) == (200, 503)
    results.append(
        (
            "missing_ledger",
            "health (expected divergence 9)",
            py_status,
            cs_status,
            None if ok else "expected Python 200 and C# 503",
        )
    )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dll", type=Path, default=DLL)
    ap.add_argument("--kind", choices=["sweep", "recorded"], default="sweep")
    args = ap.parse_args()
    if not args.dll.exists():
        sys.exit(f"{args.dll} not found: run `dotnet build dotnet/RailRisk.sln` first")
    workdir = Path(tempfile.mkdtemp(prefix="railrisk-live-"))
    results: list = []
    try:
        for case in C.cases(args.kind):
            run_case(case, args.dll, workdir, results)
        run_missing_ledger(args.dll, workdir, results)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)

    by_case: dict = {}
    for name, rid_, _py, _cs, d in results:
        n, bad = by_case.get(name, (0, 0))
        by_case[name] = (n + 1, bad + (1 if d else 0))
        if d:
            print(f"DIFF  {name} / {rid_}: {d}")
    total = sum(n for n, _ in by_case.values())
    wrong = sum(b for _, b in by_case.values())
    for name, (n, bad) in by_case.items():
        print(f"{name:18} {n:5} requests, {bad} differ")
    print(f"{total} requests, {wrong} differ")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())

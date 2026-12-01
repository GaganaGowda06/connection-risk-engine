# ruff: noqa: E501
"""Record what the Python service answers, so CI can check the C# service without Python.

Run from the repository root: uv run python dotnet/parity/record_fixtures.py

It drives the Python FastAPI app in process over the cases in cases.py and writes the requests, the
SQL that damages each ledger, and the normalised answers to
dotnet/tests/RailRisk.Tests/fixtures/endpoint_pairs.json. The C# test ReplayTests sends the same
requests to the C# service on the same ledgers and compares. An answer is stored as Python gave it
(a 422 as the inputs it rejected, `uptime_s` removed), nothing is computed here.
"""

import shutil
import tempfile
from pathlib import Path

import cases as C
from fastapi.testclient import TestClient

OUT = Path("dotnet/tests/RailRisk.Tests/fixtures/endpoint_pairs.json")


def main() -> None:
    workdir = Path(tempfile.mkdtemp(prefix="railrisk-record-"))
    out = {
        "note": "Requests and the answers the Python service gave, on the committed sample ledger and damaged copies of it",
        "cases": [],
    }
    n = 0
    for case in C.cases("recorded"):
        directory = workdir / case["name"]
        C.make_ledger(case, directory)
        C.point_python_at(directory)
        client = TestClient(C.A.app)
        recorded = []
        for r in case["requests"]:
            status, body = C.call_python(client, r)
            recorded.append({**r, "expect": C.normalise(status, body, r)})
            n += 1
        out["cases"].append(
            {
                "name": case["name"],
                "ledger": case["ledger"],
                "edits": case["edits"],
                "requests": recorded,
            }
        )
    shutil.rmtree(workdir, ignore_errors=True)
    OUT.write_text(C.dump(out))
    print(f"wrote {OUT}: {len(out['cases'])} cases, {n} requests, {OUT.stat().st_size} bytes")


if __name__ == "__main__":
    main()

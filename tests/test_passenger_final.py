"""The final test: nothing locked is touched early, nothing changes after the freeze, one run."""

import json
import subprocess
from datetime import date, timedelta
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from rail_risk.ingest import pport_extract as P
from rail_risk.passenger import final as T

LOCKED = date(2026, 11, 5)


@pytest.fixture
def gate(tmp_path, monkeypatch):
    monkeypatch.setattr(P, "FRESH_FREEZE", tmp_path / "freeze.json")
    monkeypatch.setattr(P, "FRESH_DONE", tmp_path / "scored.json")
    return tmp_path


def hours(first: date, n: int) -> set:
    return {(first + timedelta(days=i), h) for i in range(n) for h in range(24)}


def test_a_day_is_full_daytime_or_left_out():
    days = [date(2026, 11, 3 + i) for i in range(4)]
    good = hours(days[0], 4) - {(days[3], 12)}  # one hour of the last day was cut short
    assert T.kinds(days, good) == {days[0]: "daytime", days[1]: "full", days[2]: "full"}
    assert T.kinds(days, good - {(days[3], 2)})[days[2]] == "daytime"


def test_locked_files_are_not_parsed_before_the_freeze(gate, monkeypatch):
    monkeypatch.setattr(T.P, "extract", lambda *a: pytest.fail("a locked file was parsed"))
    with pytest.raises(PermissionError, match="closed"):
        T.parse([LOCKED], [gate], gate / "out", 1)


def test_a_truncated_file_counts_as_missing(gate, monkeypatch):
    d = date(2026, 9, 29)
    for h in (1, 2):
        f = gate / str(d) / f"{h:02d}.pport.gz"
        f.parent.mkdir(exist_ok=True)
        f.write_bytes(b"\x1f\x8b" + b"x" * 300)
    states = iter(["ok", "truncated"])
    monkeypatch.setattr(
        T.P, "extract", lambda files, *a: [SimpleNamespace(status=next(states)) for _ in files]
    )
    assert T.parse([d], [gate], gate / "out", 1) == {(d, 1)}


def test_a_day_that_was_scored_is_not_scored_again(tmp_path, monkeypatch):
    for name in ("changes", "arrivals"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "2026-09-29.parquet").touch()
    monkeypatch.setattr(T, "Scorer", lambda *a: pytest.fail("scored twice"))
    job = (tmp_path, date(2026, 9, 29), "full", tmp_path, "run", "train_pool")
    assert "already" in T.score_day(job)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A small repository with one model file outside git."""
    monkeypatch.chdir(tmp_path)

    def git(*a):
        subprocess.run(["/usr/bin/env", "git", *a], check=True, capture_output=True)  # noqa: S603

    git("init", "-q")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    (tmp_path / ".gitignore").write_text("model.bin\n")
    (tmp_path / "code.py").write_text("a = 1\n")
    (tmp_path / "model.bin").write_text("model")
    git("add", ".")
    git("commit", "-qm", "one", "--no-verify")
    monkeypatch.setattr(T, "frozen_files", lambda run: [T.Path("model.bin")])
    monkeypatch.setattr(T, "planned_days", lambda: [LOCKED])
    (tmp_path / "reports/final_test").mkdir(parents=True)
    path = tmp_path / "reports/final_test/freeze.json"
    path.write_text(json.dumps(T.make_freeze("run")))
    git("add", ".")
    git("commit", "-qm", "freeze", "--no-verify")
    return tmp_path


def frozen(repo):
    return T.check_freeze(repo / "reports/final_test/freeze.json")


def test_the_freeze_holds_after_it_is_committed_and_names_what_the_gate_needs(repo):
    f = frozen(repo)
    assert all(f[k] for k in P.FREEZE_KEYS)


@pytest.mark.parametrize(
    "name,text,why",
    [
        ("code.py", "a = 2\n", "changed since"),
        ("new.py", "b = 1\n", "changed since"),
        ("model.bin", "other", "not the frozen file"),
    ],
)
def test_any_change_after_the_freeze_stops_the_run(repo, name, text, why):
    (repo / name).write_text(text)
    with pytest.raises(T.NotReady, match=why):
        frozen(repo)


def test_moving_a_limit_after_the_freeze_stops_the_run(repo, monkeypatch):
    monkeypatch.setattr(T, "LIMITS", {**T.LIMITS, "max_ece": 0.1})
    with pytest.raises(T.NotReady, match="limits"):
        frozen(repo)


def test_a_freeze_needs_a_clean_tree(repo):
    (repo / "code.py").write_text("a = 3\n")
    with pytest.raises(T.NotReady, match="commit these first"):
        T.make_freeze("run")


def test_widths_never_use_the_day_itself_or_later():
    rng = np.random.default_rng(1)

    def day(d, scale):
        return pd.DataFrame(
            {"day": d, "hub": "BHM", "horizon_min": 60, "outside": rng.random(400) * scale}
        )

    df = pd.concat([day("2026-11-05", 1), day("2026-11-06", 9)], ignore_index=True)
    got = T.add_change_ranges(df, [pd.DataFrame({"hub": ["BHM"] * 400, "lead": 60, "s": rng.random(400)})], {60: 1.0})  # fmt: skip # noqa: E501
    share = got.groupby("day")["inside"].mean()
    assert share.iloc[0] == pytest.approx(0.8, abs=0.06)
    assert share.iloc[1] < 0.2  # the wild day is judged by the calm ones before it


def arrivals(model_error: float, n: int = 400) -> pd.DataFrame:
    rng = np.random.default_rng(2)
    parts = []
    for day in ("2026-11-05", "2026-11-06", "2026-12-14"):
        for h in (15, 60):
            y = rng.normal(5, 8, n)
            parts.append(pd.DataFrame({
                "day": day, "horizon_min": h, "route": rng.choice(["r1", "r2"], n), "target_min": y,
                "point": y + rng.normal(0, model_error, n),
                "persistence_point": y + rng.normal(0, 4, n), "historical_point": 5.0,
                "p_late": np.where(y >= 15, 0.97, 0.03), "historical_p": 0.1, "held": True,
                "inside": rng.random(n) < 0.8, "width": 5.0,
            }))  # fmt: skip
    return pd.concat(parts, ignore_index=True)


def test_the_goal_verdicts_can_pass_and_fail():
    good = T.arrival_report(arrivals(1.0))
    assert [good[f"goal_{k}"]["pass"] for k in (2, 3, 4)] == [True, True, True]
    assert T.arrival_report(arrivals(9.0))["goal_2"]["pass"] is False
    narrow = arrivals(1.0)
    narrow.loc[narrow["route"] == "r2", "inside"] = narrow.index[narrow["route"] == "r2"] % 2 == 0
    assert T.arrival_report(narrow)["goal_3"]["pass"] is False
    one_time = arrivals(1.0).query("horizon_min == 15")
    assert T.arrival_report(one_time)["goal_2"]["pass"] is False

"""The unseen months stay shut: no fit, tuning, replay or stray read before the final test."""

import json
from datetime import date
from types import SimpleNamespace

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from rail_risk.baselines.run import assert_train_pool_only
from rail_risk.baselines.split import network_split
from rail_risk.ingest import pport_extract as P
from rail_risk.ingest.darwin_pport import load_stage1_config, split_for
from rail_risk.serving.engine import Engine

FROZEN = dict.fromkeys(P.FREEZE_KEYS, "x")


@pytest.fixture
def gate(tmp_path, monkeypatch):
    monkeypatch.setattr(P, "FRESH_FREEZE", tmp_path / "freeze.json")
    monkeypatch.setattr(P, "FRESH_DONE", tmp_path / "scored.json")
    return tmp_path


def test_every_date_after_the_window_is_fresh_test_and_older_dates_keep_their_split():
    cfg = load_stage1_config()
    for d in (date(2026, 10, 26), date(2026, 12, 13), date(2027, 6, 1)):
        assert split_for(d, cfg) == "fresh_test"
    assert split_for(date(2026, 10, 25), cfg) == "train_pool"
    assert split_for(date(2026, 10, 23), cfg) == "oot_week"


def test_the_published_split_did_not_move():
    split, _ = network_split()
    assert (split.train[0], split.train[-1]) == (date(2025, 12, 1), date(2026, 9, 23))
    assert (split.test[0], split.test[-1]) == (date(2026, 10, 10), date(2026, 10, 16))


def test_a_fit_on_an_unseen_date_is_refused():
    with pytest.raises(RuntimeError):
        assert_train_pool_only([date(2026, 11, 5)])


def test_the_gate_needs_a_complete_freeze_and_opens_once(gate):
    def enter():
        with P.reading_split("fresh_test", "final_test"):
            assert P._ACTIVE_SPLIT == "fresh_test"

    with pytest.raises(PermissionError, match="closed"):
        enter()
    (gate / "freeze.json").write_text("not json")
    with pytest.raises(PermissionError, match="readable"):
        enter()
    (gate / "freeze.json").write_text(json.dumps({**FROZEN, "commit": ""}))
    with pytest.raises(PermissionError, match="commit"):
        enter()
    (gate / "freeze.json").write_text(json.dumps(FROZEN))
    enter()
    assert P._ACTIVE_SPLIT == "train_pool"
    (gate / "scored.json").write_text("{}")
    with pytest.raises(PermissionError, match="already"):
        enter()


def test_no_other_purpose_opens_it(gate):
    (gate / "freeze.json").write_text(json.dumps(FROZEN))
    for purpose in ("oot_replay", "february_stress", "pair_label_audit", "tuning"):
        with pytest.raises(ValueError):
            P.reading_split("fresh_test", purpose).__enter__()


def test_the_default_reader_never_returns_fresh_rows(tmp_path):
    d = tmp_path / "schedules" / "service_date=2026-11-05"
    d.mkdir(parents=True)
    pq.write_table(pa.table({"rid": ["1"], "split": ["fresh_test"]}), d / "a.parquet")
    assert P.train_pool_table(tmp_path, "schedules").num_rows == 0


@pytest.mark.parametrize("split", ["train_pool", "oot_week"])
def test_a_replay_refuses_unseen_message_files(tmp_path, split):
    d = tmp_path / "stop_updates" / "service_date=2026-11-05"
    d.mkdir(parents=True)
    (d / "2026-11-05_10.parquet").touch()
    eng = SimpleNamespace(_index=None, src=tmp_path, ssds=None, source_split=split)
    with pytest.raises(PermissionError, match="closed"):
        Engine._file_index(eng)
    eng.source_split = "fresh_test"
    assert len(Engine._file_index(eng)) == 1


def _day(root, day, split="fresh_test"):
    d = root / "schedules" / f"service_date={day}"
    d.mkdir(parents=True)
    pq.write_table(pa.table({"rid": [day], "split": [split]}), d / "a.parquet")


def test_a_retrain_reads_the_used_days_and_nothing_after_them(gate):
    for day in ("2026-12-21", "2026-12-22", "2026-12-25"):
        _day(gate, day)
    with pytest.raises(PermissionError, match="comes first"):
        P.reading_split("fresh_test", "retrain").__enter__()
    (gate / "scored.json").write_text("{}")
    days = [date(2026, 12, d) for d in (21, 22, 25)]
    con = duckdb.connect()
    with P.reading_split("fresh_test", "retrain"):
        assert P.closed_days(days, "fresh_test") == days[1:]
        for wanted in (None, days):
            got = P.train_pool_table(gate, "schedules", service_dates=wanted)
            assert got["rid"].to_pylist() == ["2026-12-21"]
        assert P.train_pool_view(con, gate, "v", "schedules", ["rid"], days)
        assert con.execute("SELECT rid FROM v").fetchall() == [("2026-12-21",)]
        assert not P.train_pool_view(con, gate, "w", "schedules", ["rid"], days[1:])
    assert (P._ACTIVE_SPLIT, P._LAST_DAY) == ("train_pool", None)
    assert P.closed_days(days, "train_pool") == days


def test_the_days_after_the_used_ones_open_for_nothing(gate):
    (gate / "freeze.json").write_text(json.dumps(FROZEN))
    (gate / "scored.json").write_text("{}")
    with pytest.raises(PermissionError, match="already"):
        P.reading_split("fresh_test", "final_test").__enter__()

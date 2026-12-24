"""The daytime rule: own files only, UK clock, whole days, and never a locked day."""

from datetime import UTC, date, datetime

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from rail_risk.ingest.pport_extract import SCHEMAS
from rail_risk.passenger import daytime as D

DAY = date(2026, 9, 29)  # summer time: UK clock is UTC + 1


def at(h, m=0, day=29):
    return datetime(2026, 9, day, h, m, tzinfo=UTC)


def write(root, table, stem, rows, day=DAY, split="train_pool"):
    d = root / table / f"service_date={day}"
    d.mkdir(parents=True, exist_ok=True)
    cols = {f.name: [r.get(f.name) for r in rows] for f in SCHEMAS[table]}
    cols["split"] = [split] * len(rows)
    pq.write_table(pa.table(cols, schema=SCHEMAS[table]), d / f"{stem}.parquet")


def points(rid, dep, arr, seen):
    return [
        {"rid": rid, "seq": 0, "tpl": "A", "pt_dep": dep, "message_time": seen},
        {"rid": rid, "seq": 1, "tpl": "B", "pt_arr": arr, "message_time": seen},
    ]


def test_the_window_is_uk_time_and_includes_both_edges(tmp_path):
    seen = at(1)
    rows = (
        points("first", at(4), at(5), seen)  # 05:00 UK
        + points("early", at(3, 59), at(5), seen)
        + points("last", at(19), at(20), seen)  # 21:00 UK
        + points("late", at(19), at(20, 1), seen)
        + points("overnight", at(22), at(4, 30, 30), seen)
    )
    write(tmp_path, "schedule_points", "2026-09-29_02", rows)
    assert D.daytime_trains(tmp_path, DAY) == {"first", "last"}


def test_the_first_timetable_decides_not_a_later_one(tmp_path):
    rows = points("moved", at(10), at(11), at(1)) + points("moved", at(20), at(22), at(9))
    write(tmp_path, "schedule_points", "2026-09-29_02", rows)
    assert D.daytime_trains(tmp_path, DAY) == {"moved"}


def test_only_the_days_own_files_are_used_even_for_the_outcome(tmp_path):
    root, own = tmp_path / "root", tmp_path / "own"

    def arrival(when, seen):
        return [{"rid": "1", "tpl": "B", "event": "arr", "actual": when, "message_time": seen}]

    write(root, "stop_updates", "2026-09-28_23", arrival(at(1), at(22, 0, 28)))
    write(root, "stop_updates", "2026-09-29_12", arrival(at(11), at(11, 1)))
    write(root, "stop_updates", "2026-09-30_00", arrival(at(12), at(23, 30)))
    assert D.own_files(root, DAY, own) == 1
    got = pd.read_parquet(own / "stop_actuals" / f"service_date={DAY}" / "part.parquet")
    assert list(got["actual"]) == [pd.Timestamp(at(11))]


def test_a_day_with_a_missing_hour_is_refused(tmp_path):
    for h in range(23):
        write(tmp_path, "stop_updates", f"{DAY}_{h:02d}", [{"rid": "1", "message_time": at(h)}])
    with pytest.raises(ValueError, match="23 of its 24"):
        D.build_day(tmp_path, DAY, {}, None, None, 1)


def test_a_locked_day_is_refused_before_any_file_is_opened(tmp_path):
    with pytest.raises(PermissionError, match="locked"):
        D.build_day(tmp_path, date(2026, 11, 5), {}, None, None, 1)
    assert not list(tmp_path.iterdir())


def test_both_trains_must_run_in_the_daytime():
    df = pd.DataFrame({"in_rid": ["a", "a", "x"], "out_rid": ["b", "x", "b"]})
    assert len(D.keep_daytime(df, {"a", "b"})) == 1

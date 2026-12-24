import gzip
import os
from datetime import date, timedelta

import pytest

from rail_risk import data_quality as Q

D = date(2026, 9, 9)  # a Wednesday in a throwaway window


def write(root, day, hour, size=4000):
    p = root / day.isoformat() / f"{hour:02d}.pport.gz"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(gzip.compress(os.urandom(size)))
    return p


@pytest.fixture
def root(tmp_path):
    for i in range(-2, 5):
        for h in range(24):
            write(tmp_path, D + timedelta(days=i), h)
    return tmp_path


def verdict(root, day=D, extra=()):
    files = Q.find_files([root, *extra], [D + timedelta(days=i) for i in range(-2, 5)])
    return Q.judge([day], files, Q.reference_sizes(files))[0]


def test_a_full_day_is_usable(root):
    assert verdict(root).verdict == "usable"


def test_a_missing_hour_makes_the_day_gappy_and_is_named(root):
    (root / D.isoformat() / "09.pport.gz").unlink()
    q = verdict(root)
    assert (q.verdict, q.missing_hours, q.present) == ("gappy", [9], 23)


def test_a_broken_file_does_not_count_as_present(root):
    (root / D.isoformat() / "10.pport.gz").write_bytes(b"<html>error</html>" * 50)
    q = verdict(root)
    assert (q.verdict, q.broken_hours) == ("gappy", [10])


def test_a_good_second_copy_repairs_a_broken_one(root, tmp_path_factory):
    (root / D.isoformat() / "10.pport.gz").write_bytes(b"")
    other = tmp_path_factory.mktemp("other")
    write(other, D, 10)
    assert verdict(root, extra=[other]).verdict == "usable"


def test_a_day_whose_next_night_is_missing_is_an_edge_gap(root):
    (root / (D + timedelta(days=1)).isoformat() / "02.pport.gz").unlink()
    assert verdict(root).verdict == "edge_gap"


def test_an_unusually_small_hour_is_flagged_not_failed(root):
    write(root, D, 12, size=600)
    q = verdict(root)
    assert (q.verdict, q.small_hours) == ("check_size", [12])


def test_no_files_is_missing(root):
    for p in (root / D.isoformat()).glob("*"):
        p.unlink()
    assert verdict(root).verdict == "missing"


def test_the_spring_clock_change_day_needs_23_hours(tmp_path):
    q = Q.judge([date(2026, 3, 29)], {}, {})[0]
    assert q.expected == 23

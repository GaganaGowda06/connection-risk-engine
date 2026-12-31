# ruff: noqa: E501, F811
"""A day whose list was missed is filled from the timetable file, and gives way to the feed."""

from datetime import date, datetime
from types import SimpleNamespace

import pytest

from rail_risk.passenger import feed as F
from rail_risk.passenger.board import Board
from rail_risk.passenger.clock import LONDON
from rail_risk.passenger.live import LiveBoard, from_json
from rail_risk.passenger.timetable import Timetable, build
from test_passenger import DAY, E
from test_passenger_live import RID, live, location, msg, ref, timetable  # noqa: F401
from test_passenger_tickets import tiny_zip

RUN = {"rid": "202610087199999", "toc": "XC", "headcode": "1A99",
       "stops": [(1, "BHAMNWS", None, E("11:17")), (2, "COVNTRY", E("11:38"), None)]}  # fmt: skip


def test_the_timetable_names_trains_as_the_feed_does(tmp_path):
    build(tiny_zip(tmp_path), tmp_path / "t.sqlite", date(2026, 12, 25))
    t = Timetable(tmp_path / "t.sqlite")
    runs = {r["rid"]: r for r in t.runs(date(2026, 12, 29))}
    assert set(runs) == {"202612296500001", "202612296500002", "202612296500003"}  # A is 65, no bus
    first = runs["202612296500001"]
    assert first["toc"] == "VT" and [x[1] for x in first["stops"]] == ["NEWST", "EUSTON"]
    nine = datetime(2026, 12, 29, 9, 5, tzinfo=LONDON).timestamp()
    assert first["stops"][0][3] == nine  # that day's own version
    assert "202612286500001" not in {r["rid"] for r in t.runs(date(2026, 12, 28))}  # taken out


@pytest.fixture
def filled(live, tmp_path):
    live.take(from_json(msg("10:46:30", schedule=timetable())))
    known = {**RUN, "rid": RID}  # one the feed has named is left alone
    assert live.fill(DAY if isinstance(DAY, date) else date(2026, 10, 8), [RUN, known]) == 1
    live.commit()
    return live


def test_a_filled_train_is_found_and_marked_until_the_feed_reports_it(filled, tmp_path):
    b = Board(tmp_path / "live.sqlite")
    now = E("10:50")
    assert RUN["rid"] in b.candidates("BHM", "dep", E("11:00"), E("12:00"), now, "COV")
    t = b.train(RUN["rid"], now)
    assert t["headcode"] == "1A99" and all(c["filled"] for c in t["calls"])
    assert not any(c["filled"] for c in b.train(RID, now)["calls"])
    ts = {
        "rid": RUN["rid"],
        "Location": {"tpl": "BHAMNWS", "wtd": "12:17", "ptd": "12:17", "dep": {"et": "12:25"}},
    }  # UK time
    filled.take(from_json(msg("10:55:00", TS=ts)))
    filled.commit()
    t = b.train(RUN["rid"], E("10:56"))
    assert not t["calls"][0]["filled"] and t["calls"][0]["dep_est"] == E("11:25")


def test_the_mark_is_kept_over_a_restart_and_old_days_go(filled, tmp_path, ref):
    filled.close()
    again = LiveBoard(tmp_path / "live.sqlite", ref)
    assert again.filled == {RUN["rid"]}
    again.forget(date(2026, 10, 12))
    assert not again.filled and not again.con.execute("SELECT 1 FROM filled").fetchone()
    again.con.execute("COMMIT")
    again.con.execute("BEGIN")
    filled.con = again.con  # the fixture closes it


def test_only_a_missed_list_is_filled_and_only_once(live, tmp_path, monkeypatch):
    monkeypatch.setattr(F, "TIMETABLE", str(tmp_path / "t"))
    (tmp_path / "t").touch()
    monkeypatch.setattr(
        F, "Timetable", lambda p: SimpleNamespace(runs=lambda d: [RUN], places=lambda: [])
    )
    f = F.Feeder(live)
    at = lambda h: datetime(2026, 10, 8, h, 30, tzinfo=LONDON)  # noqa: E731
    live.take(from_json(msg("10:46:30", schedule=timetable())))
    assert f.fill_gaps(at(2)) is None  # its list may still come
    assert f.fill_gaps(at(12)) == 1
    assert f.fill_gaps(at(13)) is None
    night = E("23:00") // 60 - 1440 + 45  # a night with no silence, and a board from before it
    live.con.execute("DELETE FROM meta WHERE k = 'filled'")
    live.con.execute("UPDATE meta SET v = ? WHERE k = 'since'", (str(E("10:00") - 86400),))
    live.con.executemany(
        "INSERT OR IGNORE INTO minutes VALUES (?)", [(night + m,) for m in range(0, 200, 5)]
    )
    assert f.fill_gaps(at(12)) is None


def test_stations_our_list_has_no_code_for_come_from_the_timetable(live, tmp_path):
    """The Elizabeth line's own platforms under London have a code of their own."""
    sched = timetable(DT={"tpl": "PADTLL", "act": "TF", "pta": "11:40", "wta": "11:40"})
    live.take(from_json(msg("10:46:30", schedule=sched)))  # written before the code was known
    assert live.con.execute("SELECT crs FROM calls WHERE tpl = 'PADTLL'").fetchone()[0] is None
    more = [("PADTLL", "PAD", "Paddington"), ("BHAMNWS", "XXX", "Not this")]
    assert live.add_places(more, {"PAD": "London Paddington"}) == 1
    live.commit()
    b = Board(tmp_path / "live.sqlite")
    now = E("10:50")
    assert RID in b.candidates("BHM", "dep", E("09:00"), E("12:00"), now, "PAD")
    end = b.train(RID, now)["calls"][-1]
    assert end["crs"] == "PAD" and end["name"] == "London Paddington"
    assert b.station_name("BHM") == "Birmingham New Street"
    assert live.add_places(more, {}) == 0  # and only once


def test_the_timetable_file_names_its_stations(tmp_path):
    build(tiny_zip(tmp_path), tmp_path / "t.sqlite", date(2026, 12, 25))
    assert ("EUSTON", "EUS", "Eus") in Timetable(tmp_path / "t.sqlite").places()

# ruff: noqa: E501, F811
"""The early warning, being there by a time and following a journey."""

import sqlite3
from datetime import date

import numpy as np
import pytest
from tests.test_passenger import EARLY, GONE, IN, OUT, E, client, day  # noqa: F401

from rail_risk.passenger import api as A
from rail_risk.passenger import journeys as J
from rail_risk.passenger import planner as P
from rail_risk.passenger import turns as U

CHANGE = f"{IN}-{OUT}-BHM"


def link(root, expected, told="08:20", off=0):
    """EARLY's vehicle forms OUT at New Street (09:20), and is now expected there at `expected`."""
    con = sqlite3.connect(root / "board.sqlite")
    con.execute("INSERT INTO turns VALUES (?, ?, 'NEWST', ?, ?)", (EARLY, OUT, E("02:00"), 0))
    if off:
        con.execute("INSERT INTO turns VALUES (?, ?, 'NEWST', ?, 1)", (EARLY, OUT, E("08:25")))
    con.execute("INSERT INTO events VALUES (?, 'NEWST', ?, NULL, 'arr', ?, ?, NULL, 0, NULL, 0)",
                (EARLY, E("08:30"), E(told), E(expected)))  # fmt: skip
    con.commit()
    con.close()


def test_a_vehicle_that_cannot_be_back_in_time_warns_before_the_feed_does(client, day):
    link(day, "09:25")
    w = client("08:30").get(f"/api/train/{OUT}").json()["warning"]
    assert w["chance_late_5"] > 0.4 > w["others_late_5"] and not w["boards_say_late"]
    assert w["at"] == "Birmingham New Street" and w["arrival"]["late_min"] == 55
    assert client("08:19").get(f"/api/train/{OUT}").json()["warning"] is None  # not known yet


def test_a_vehicle_back_in_time_or_unlinked_gives_no_warning(client, day):
    link(day, "09:10")
    assert client("08:30").get(f"/api/train/{OUT}").json()["warning"] is None


def test_a_withdrawn_link_stops_the_warning(client, day):
    link(day, "09:25", off=1)
    assert client("08:24").get(f"/api/train/{OUT}").json()["warning"]
    assert client("08:30").get(f"/api/train/{OUT}").json()["warning"] is None


def test_the_warning_moves_the_arrival_later(client, day):
    before = client("08:30").get(f"/api/train/{OUT}").json()["prediction"]["items"][0]
    link(day, "09:35")
    A._trains = (0, {})
    after = client("08:30").get(f"/api/train/{OUT}").json()["prediction"]["items"][0]
    assert after["likely"] > before["likely"] and after["range80"][1] > before["range80"][1]


def test_a_short_planned_turn_is_not_called_late():
    assert U.short_by(back=0, dep=120, plan=0) == 0  # 2 minutes were planned and are still there
    assert U.short_by(back=600, dep=600, plan=0) == U.TURN_MIN
    assert U.Turns().read(30, 0.5) is None and U.Turns().read(200, 30) is None
    assert U.Turns().read(60, 7)["late_5"] > 0.4


def test_the_warning_is_never_learned_from_locked_days(tmp_path):
    with pytest.raises((PermissionError, ValueError)):
        U.looks(tmp_path, date(2026, 12, 22))


# ---- there by a time


def journey(rid, dep, arr, sd=0.0):
    q = np.full(len(J.LEVELS), float(arr)) + np.linspace(-sd, sd, len(J.LEVELS))
    return {"id": rid, "hub": None, "kind": "direct", "cancelled": False, "leaves": dep, "tocs": ["VT"],
            "start": {"dep": dep}, "finish": {"arr": arr}, "trip": J.Trip([(1.0, q)])}  # fmt: skip


class World:
    """Three trains an hour apart, each cancelled with the chance the planner gives a far one."""

    def __init__(self, found):
        self.found = found

    def options_for(self, o, d, now, at, minutes, ahead):
        assert ahead
        return [dict(x) for x in self.found]

    def iso(self, t):
        return "2026-10-08T00:00:00"

    def known_train(self, rid, now):
        dep = next(x["leaves"] for x in self.found if x["id"] == rid)
        return {"calls": [{"dep": dep, "dep_actual": None}]}

    def turn(self, t, now):
        return None


def test_the_latest_journey_that_is_sure_enough_is_picked():
    h = 3600
    w = World([journey("a", 9 * h, 10 * h), journey("b", 10 * h, 11 * h), journey("c", 11 * h, 12 * h, sd=h)])  # fmt: skip
    got = P.arrive_by(w, "X", "Y", 12 * h, 8 * h, 0.9)
    assert got["pick"]["id"] == "b" and [x["id"] for x in got["later"]] == ["c"]
    assert got["earlier"][0]["id"] == "a"
    b = got["pick"]
    assert 1 - b["off"] < b["by"] < 1  # a cancelled train leaves the next one to try
    alone = P.arrive_by(World([w.found[2]]), "X", "Y", 12 * h, 8 * h, 0.9)
    assert alone["pick"] is None and alone["safest"]["id"] == "c"


def test_the_api_says_what_it_can_and_refuses_a_time_that_has_passed(client):
    c = client("08:30")
    q = {"from": "BHM", "to": "EUS", "by": "2026-10-08T13:00", "sure": 80}
    r = c.get("/api/by", params=q).json()
    assert r["pick"]["rids"] == [OUT] and 0.8 <= r["pick"]["chance_in_time"] < 1
    assert c.get("/api/by", params={**q, "by": "2026-10-08T09:00"}).status_code == 422
    assert c.get("/api/by", params={**q, "by": "2026-12-25T09:00"}).status_code == 422
    assert c.get("/api/by", params={**q, "sure": 100}).status_code == 422
    early = c.get("/api/by", params={**q, "by": "2026-10-08T11:00"}).json()
    assert early["pick"] is None and early["safest"] is None


def test_a_change_with_no_chance_and_no_later_train_has_no_end():
    class C:
        finish = {"arr": 1, "arr_est": None, "arr_actual": None}

    assert A.whole_trip(C(), {"chance_of_making_it": 0.0, "first_score_at": None}, [], 0) is None


# ---- following a journey


def follow(c, mine=CHANGE, frm="BRI", to="EUS"):
    r = c.get("/api/watch", params={"mine": mine, "from": frm, "to": to})
    assert r.status_code == 200, r.text
    return r.json()


def test_following_moves_along_with_the_journey(client):
    assert follow(client("08:01"))["stage"] == "waiting"
    on = follow(client("08:20"))
    assert on["stage"] == "riding" and on["next"]["at"] == "Birmingham New Street"
    assert on["then"]["departure"]["planned"].startswith("2026-10-08T10:20") and on["alert"] is None
    end = follow(client("09:07"), IN, "BRI", "BHM")
    assert end["stage"] == "arrived" and end["arrival"]["late_min"] == 6


def test_a_lost_second_train_is_told_and_a_lost_chance_does_not_change_the_plan(client, monkeypatch):  # fmt: skip
    gone = follow(client("09:11"))
    assert gone["stage"] == "changing" and gone["alert"]["code"] == "cancelled"
    assert gone["alert"]["pick"] is None  # nothing else runs that day
    monkeypatch.setattr(P, "UNLIKELY", 0.9)
    a = follow(client("08:20"))["alert"]
    assert a["code"] == "unlikely" and a["pick"] is None


def test_a_train_with_no_departure_report_is_not_waited_for_once_it_is_further_on():
    calls = [{"seq": 0, "arr_actual": None, "dep_actual": None}, {"seq": 1, "arr_actual": None, "dep_actual": None}]  # fmt: skip
    assert P._still_waiting({"calls": calls}, calls[0])
    calls[1]["arr_actual"] = 5
    assert not P._still_waiting({"calls": calls}, calls[0])


assert GONE  # shared names, imported so that the fixtures above resolve

# ruff: noqa: E501, E731, F811
"""Messages about lines and stations, how full trains are, the map, and journeys with more changes."""

from datetime import date
from types import SimpleNamespace

import pytest

from rail_risk.passenger import api as A
from rail_risk.passenger import today as Y
from rail_risk.passenger.live import LiveBoard, from_json
from test_passenger import IN, OUT, E, client, day  # noqa: F401
from test_passenger_live import RID, live, location, msg, ref, timetable  # noqa: F401

LINK = "https://www.nationalrail.co.uk/service-disruptions/rugby-20261008/"
STOPS = [{"crs": "COV"}, {"crs": "EUS"}]


def note(ident="1", stations=STOPS, text=None, **more):
    text = text or {"p": {"": ["Trains through Rugby may be delayed. Latest information can be found in the Disruptions area of the ", "."],
                          "a": {"href": LINK, "": "National Rail website"}}}  # fmt: skip
    return {"id": ident, "cat": "Train", "sev": "1", "Station": stations, "Msg": text, **more}


@pytest.fixture
def site(client, live, tmp_path, monkeypatch):
    """The site on a live board, once messages have been taken."""

    def at(when, *messages):
        for m in messages:
            assert live.take(from_json(m))
        live.commit()
        monkeypatch.setattr(A, "BOARD", tmp_path / "live.sqlite")
        monkeypatch.setattr(A, "_local", SimpleNamespace())
        monkeypatch.setattr(A, "_trains", {})
        monkeypatch.setattr(A, "TIMETABLE", tmp_path / "none")
        return client(when)

    return at


def test_a_message_reaches_the_journeys_it_is_about_and_goes_when_taken_back(site):
    c = site("08:50", msg("09:46:00", schedule=timetable(), OW=note()))
    got = c.get("/api/trains?from=COV&to=EUS").json()["notes"]
    assert [n["text"] for n in got] == ["Trains through Rugby may be delayed."]
    assert got[0]["url"] == LINK and got[0]["kind"] == "line" and "stations" not in got[0]
    assert not c.get("/api/trains?from=BHM&to=EUS").json()["notes"]  # only one of its ends is named
    assert len(c.get(f"/api/train/{RID}").json()["notes"]) == 1  # it stops at both
    assert len(c.get("/api/disruption?station=COV").json()["notes"]) == 1
    assert len(c.get("/api/disruption").json()["notes"]) == 1
    c = site("08:55", msg("09:52:00", OW={"id": "1", "cat": "Train", "sev": "1", "Msg": "Ended"}))
    assert not c.get("/api/disruption").json()["notes"]


def test_a_lift_fault_is_told_at_its_station_only(site):
    lift = note(
        "2", {"crs": "COV"}, "The lifts are out of order at Coventry station.", cat="Station"
    )
    c = site("08:50", msg("09:46:00", schedule=timetable(), OW=lift))
    got = c.get("/api/trains?from=COV&to=EUS").json()["notes"]
    assert got[0]["kind"] == "lift" and got[0]["at"] == ["Coventry"]
    assert not c.get("/api/disruption").json()["notes"]
    ask = lambda q: c.post("/api/ask", json={"text": q, "page": {}, "tickets": []}).json()["answer"]
    assert "out of order" in ask("are the lifts working at Coventry")
    assert "may not have every message" in ask("are the lifts working at London Euston")
    assert "haven't been told" in ask(
        "any disruption between Birmingham New Street and London Euston"
    )


@pytest.mark.parametrize("bad", [
    {"href": "https://evil.example/", "": "here"}, {"href": "javascript:alert(1)", "": "here"},
    {"href": "https://www.nationalrail.co.uk.evil.example/", "": "here"},
])  # fmt: skip
def test_only_national_rail_is_ever_linked(site, bad):
    c = site("08:50", msg("09:46:00", OW=note(text={"": "<b>Delays</b> ", "a": bad})))
    n = c.get("/api/disruption").json()["notes"][0]
    assert n["url"] is None and n["text"].startswith(
        "<b>Delays</b>"
    )  # words, for the page to print


def test_messages_are_dropped_when_out_of_date_hidden_or_after_a_long_silence(site, live):
    c = site("08:50", msg("09:46:00", OW=[note("1"), note("2", suppress="true")]))
    assert len(c.get("/api/disruption").json()["notes"]) == 1
    me = SimpleNamespace(board=A.board, iso=A.iso)
    assert not Y.notes(me, E("08:46") + 86400 + 60)
    live.take(
        from_json(msg("11:30:00", schedule=timetable()))
    )  # what was taken back meanwhile is lost
    assert not live.con.execute("SELECT 1 FROM notes").fetchone()


def test_two_paragraphs_do_not_run_together(live):
    live.take(
        from_json(
            msg("09:46:00", OW=note(text={"p": ["Lift broken at Coventry", "Use the ramp."]}))
        )
    )
    assert (
        live.con.execute("SELECT body FROM notes").fetchone()[0]
        == "Lift broken at Coventry. Use the ramp."
    )


def load(tpl, *coaches):
    return {
        "rid": RID,
        "tpl": tpl,
        "fid": "x",
        "loading": [{"coachNumber": str(i + 1), "": str(n)} for i, n in enumerate(coaches)],
    }


def test_how_full_each_coach_is_and_the_emptiest_one(site):
    cars = {"rid": RID, "formation": {"fid": "x", "coaches": {"coach": [
        {"coachNumber": "1", "coachClass": "First"}, {"coachNumber": "2", "coachClass": "Standard", "toilet": "Accessible"},
        {"coachNumber": "3", "coachClass": "Standard", "toilet": {"status": "NotInService", "": "Standard"}}]}}}  # fmt: skip
    c = site("08:50", msg("09:40:00", schedule=timetable(), scheduleFormations=cars, formationLoading=load("BHAMNWS", 1, 90, 90)),
             msg("09:46:00", formationLoading=load("COVNTRY", 5, 70, 30)))  # fmt: skip
    x = c.get(f"/api/train/{RID}").json()["loading"]
    assert (
        x["at"] == "Coventry"
        and x["full"] == 35
        and [k["full"] for k in x["coaches"]] == [5, 70, 30]
    )
    assert x["quietest"] == "3"  # not First
    assert [k["toilet"] for k in x["coaches"]] == [
        False,
        True,
        False,
    ]  # one that's out of use doesn't count
    c = site(
        "08:52",
        msg(
            "09:51:00",
            serviceLoading={
                "rid": RID,
                "tpl": "EUSTON",
                "loadingPercentage": {"type": "Typical", "": "44"},
            },
        ),
    )
    x = c.get(f"/api/train/{RID}").json()["loading"]
    assert x["full"] == 44 and x["coaches"] == [] and x["quietest"] is None


def test_a_bad_figure_is_left_out(live):
    live.take(from_json(msg("09:46:00", formationLoading=load("COVNTRY", 101, "x", 20))))
    assert live.counts["unreadable"] == 1
    assert not live.con.execute("SELECT 1 FROM loads WHERE pct > 100").fetchone()


def test_an_older_live_file_gets_the_new_tables(tmp_path, ref):
    b = LiveBoard(tmp_path / "o.sqlite", ref)
    for t in ("notes", "loads", "cars", "filled"):
        b.con.execute(f"DROP TABLE {t}")
    b.close()
    b = LiveBoard(tmp_path / "o.sqlite", ref)
    b.take(from_json(msg("09:46:00", OW=note(), formationLoading=load("COVNTRY", 5))))
    assert b.con.execute("SELECT count(*) FROM loads").fetchone()[0] == 1
    b.forget(date(2026, 10, 20))
    assert not b.con.execute("SELECT 1 FROM loads").fetchone()
    b.close()


# ---- the map

SPOTS = {"BHM": (52.0, -2.0), "COV": (52.0, -1.0), "EUS": (51.0, 0.0)}


def test_the_map_puts_the_train_between_its_last_report_and_its_next_stop(site, monkeypatch):
    monkeypatch.setattr(Y, "_spots", lambda: SPOTS)
    monkeypatch.setattr(Y, "_crs_of", lambda: {"BHAMNWS": "BHM", "COVNTRY": "COV", "EUSTON": "EUS"})
    c = site("09:00", msg("09:40:00", schedule=timetable()))
    w = c.get(f"/api/where/{RID}").json()
    assert w["state"] == "waiting" and w["at"] == [52.0, -2.0]
    c = site(
        "09:11", msg("10:11:00", TS=location(dep={"at": "10:41"}))
    )  # the train ran early in this test
    w = c.get(f"/api/where/{RID}").json()
    assert w["words"].startswith("Left Coventry") and [x["done"] for x in w["stops"]] == [
        True,
        True,
        False,
    ]
    c = site("10:10")
    w = c.get(f"/api/where/{RID}").json()
    assert w["state"] == "moving" and -1 < w["at"][1] < 0 and w["stops"][-1]["time"]
    assert c.get("/api/where/202610089999999").status_code == 404
    assert c.get("/api/where/x").status_code == 422


def test_a_cancelled_train_is_not_on_the_map(site):
    c = site(
        "08:50",
        msg("09:46:00", schedule=timetable()),
        msg("09:47:00", schedule=timetable(deleted="true")),
    )
    assert c.get(f"/api/where/{RID}").status_code == 404


# ---- more changes


def test_a_planned_journey_takes_todays_times_and_goes_when_a_change_fails(client, monkeypatch):
    c = client("08:00")
    now, b = A.clock().now(), A.board()
    one, two = A.known_train(IN, now), A.known_train(OUT, now)
    zero = E("08:00") - 9 * 3600
    a, x = one["calls"][0], next(k for k in one["calls"] if k["crs"] == "BHM")
    y, z = next(k for k in two["calls"] if k["crs"] == "BHM"), two["calls"][-1]
    leg = lambda p, q, k, t: {
        "from": p["crs"],
        "to": q["crs"],
        "dep": (p["dep"] - zero) // 60,
        "arr": (q["arr"] - zero) // 60,
        "plat": None,
        "to_plat": None,
        "toc": t["toc"],
        "bus": False,
        "how": None,
        "hc": t["headcode"],
        "key": k,
    }
    j = {"legs": [leg(a, x, IN, one), leg(y, z, OUT, two)], "overtaken": False}
    j |= {"dep": j["legs"][0]["dep"], "arr": j["legs"][1]["arr"]}
    plan = SimpleNamespace(covers=lambda d: True, rid=lambda key, on: key)
    monkeypatch.setattr(A, "timetable", lambda: plan)
    monkeypatch.setattr(A, "plan_day", lambda o, d, on, way=None: [j])
    got = c.get("/api/more-ways?from=BRI&to=EUS").json()["journeys"]
    assert len(got) == 1 and [k["rid"] for k in got[0]["legs"]] == [IN, OUT]
    assert got[0]["change"] == "change at Birmingham New Street" and got[0]["spare_min"] >= 0
    monkeypatch.setattr(A, "minutes_needed", lambda *k: 90)  # not enough time any more
    assert not c.get("/api/more-ways?from=BRI&to=EUS").json()["journeys"]
    monkeypatch.setattr(A, "minutes_needed", lambda *k: 2)
    monkeypatch.setattr(plan, "rid", lambda key, on: None)  # a train that isn't running
    assert not c.get("/api/more-ways?from=BRI&to=EUS").json()["journeys"]
    assert b.station_name("BHM")


def test_without_a_timetable_file_there_are_no_more_ways(site):
    assert (
        site("08:50", msg("09:46:00", schedule=timetable()))
        .get("/api/more-ways?from=BHM&to=EUS")
        .json()["journeys"]
        == []
    )


def test_cancelled_trains_are_told_even_when_no_message_was_sent(site):
    c = site("08:50", msg("09:46:00", schedule=timetable()), msg("09:47:00", schedule=timetable(
        OR={"tpl": "BHAMNWS", "act": "TB", "ptd": "10:20", "wtd": "10:20", "can": "true"})))  # fmt: skip
    a = c.post(
        "/api/ask",
        json={
            "text": "any problems between Birmingham New Street and London Euston",
            "page": {},
            "tickets": [],
        },
    ).json()
    assert a["answer"].startswith("1 of the 1 direct trains in the next 2 hours is cancelled")

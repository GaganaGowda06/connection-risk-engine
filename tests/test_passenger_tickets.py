# ruff: noqa: E501
"""Demo tickets: who is eligible for a refund, how much, and which ticket was meant."""

import pytest

from rail_risk.passenger import api as A
from rail_risk.passenger import journeys as J
from rail_risk.passenger import tickets as T
from test_passenger import IN, OUT, client, day  # noqa: F401


def facts(toc, name, late, **over):
    return {"to": "Coventry", "late_min": late, "counted_on": "planned", "cancelled": False, "p_15_late": None,
            "travel_day": "2026-10-08", "rule": J.claim_rule(toc, name, late), **over}  # fmt: skip


SINGLE = {"type": "single", "price": 50.0}


def test_five_minutes_late_is_not_eligible_whoever_ran_the_train():
    for toc, name in (("VT", "Avanti West Coast"), ("XC", "CrossCountry"), ("LM", "LNR")):
        text, links = T.said(facts(toc, name, 5), SINGLE, None)
        assert "5 minutes late" in text and "not eligible" in text and not links and "£" not in text


@pytest.mark.parametrize(
    "late,kind,money",
    [(14, "single", None), (15, "single", "12.50"), (29, "return", "6.25"), (30, "single", "25.00"),
     (60, "return", "25.00"), (120, "return", "50.00")],
)  # fmt: skip
def test_the_amount_follows_the_companys_own_steps(late, kind, money):
    text, links = T.said(facts("VT", "Avanti West Coast", late), {"type": kind, "price": 50.0}, None)  # fmt: skip
    if money is None:
        assert "not eligible" in text and "1 minute short" in text and not links
    else:
        assert f"£{money} of the £50.00" in text and "5 November" in text
        assert links[0]["href"].startswith("https://www.avantiwestcoast.co.uk/")


def test_no_amount_without_a_price_or_a_rule_we_have_read():
    text, links = T.said(facts("XC", "CrossCountry", 40), SINGLE, None)
    assert "may be eligible" in text and "£" not in text and "crosscountry" in links[0]["href"]
    text, _ = T.said(facts("VT", "Avanti West Coast", 40), {"type": "single", "price": None}, None)
    assert "50% of a single" in text and "£" not in text
    # one code, two companies: both pages, and no sum
    assert len(T.said(facts("LM", "LNR", 40), SINGLE, None)[1]) == 2


def test_a_cancelled_train_gives_both_choices():
    text, links = T.said(facts("VT", "Avanti West Coast", None, cancelled=True), SINGLE, None)
    assert "£50.00" in text and "no fee" in text and "nationalrail" in links[0]["href"]


ONE = {"mine": IN, "from": "BRI", "to": "BHM", "dep": "09:00", "type": "single", "price": 50}
TWO = {"mine": OUT, "from": "BHM", "to": "EUS", "dep": "10:20", "type": "single", "price": 80}


def asked(c, text, tickets, page=None, again=None):
    body = {"text": text, "page": page or {}, "tickets": tickets, "again": again}
    r = c.post("/api/ask", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def test_one_ticket_is_taken_as_the_one_meant(client):  # noqa: F811
    r = asked(client("09:07"), "can I get a refund?", [ONE])
    assert "6 minutes late" in r["answer"] and "not eligible" in r["answer"]
    assert "isn't finished" in asked(client("08:30"), "am I owed anything", [ONE])["answer"]


def test_two_tickets_are_asked_about_and_the_reply_is_understood(client):  # noqa: F811
    c = client("09:07")
    r = asked(c, "refund please", [ONE, TWO])
    assert r["again"] == "claim" and len(r["choices"]) == 2
    then = asked(c, r["choices"][0], [ONE, TWO], again=r["again"])
    assert "6 minutes late" in then["answer"]
    assert "6 minutes late" in asked(c, "the Bristol one", [ONE, TWO], again="claim")["answer"]
    # the page of a ticket says which one
    page = {k: ONE[k] for k in ("mine", "from", "to")}
    assert "6 minutes late" in asked(c, "refund", [ONE, TWO], page)["answer"]


def test_tickets_are_listed_and_never_change_a_question_about_another_train(client):  # noqa: F811
    c = client("08:50")
    assert "2 demo tickets" in asked(c, "show my tickets", [ONE, TWO])["answer"]
    other = asked(c, "where is the 10:20 from Birmingham New Street to London Euston", [ONE])
    assert other["page"]["mine"] == OUT
    bad = {**ONE, "price": -1}
    assert c.post("/api/ask", json={"text": "refund", "tickets": [bad]}).status_code == 422


def test_trains_to_try_have_really_arrived_late(client):  # noqa: F811
    for t in client("09:10").get("/api/ran-late").json()["trains"]:
        assert t["late_min"] >= 10


# ---- buses in place of trains


def test_a_bus_is_shown_as_a_bus_and_never_as_a_train(client):  # noqa: F811
    r = client("08:50").get("/api/trains", params={"from": "BHM", "to": "EUS"}).json()
    assert [b["departure"][11:16] for b in r["buses"]] == ["10:25"]
    assert r["buses"][0]["rid"] not in {t["rid"] for t in r["trains"]}
    board = client("08:50").get("/api/board", params={"station": "BHM"}).json()
    assert board["buses"][0]["to"] == "London Euston"
    # to a place the bus doesn't go, only its presence is told
    r = client("08:50").get("/api/trains", params={"from": "BHM", "to": "MAN"}).json()
    assert r["buses"] == [] and r["buses_elsewhere"] == 1


def test_a_live_bus_is_kept_until_it_is_taken_out(tmp_path, day):  # noqa: F811
    from rail_risk.passenger.board import Board
    from rail_risk.passenger.live import LiveBoard

    con = LiveBoard(tmp_path / "live.sqlite", day / "st.parquet").con
    rid = "202610080000009"
    for seq, crs, arr, dep in ((0, "BHM", None, 100), (5, "EUS", 900, None)):
        con.execute("INSERT INTO buses VALUES (?,?,?,?,?,?,?,?,?)", (rid, 10, "VT", 0, seq, crs, arr, dep, 0))  # fmt: skip
    con.execute("INSERT INTO buses VALUES (?,?,?,?,?,?,?,?,?)", (rid, 50, "VT", 1, -1, None, None, None, 0))  # fmt: skip
    con.execute("COMMIT") if con.in_transaction else None
    b = Board(tmp_path / "live.sqlite")
    assert len(b.buses("BHM", "EUS", 0, 200, 20)) == 1
    assert b.buses("BHM", "EUS", 0, 200, 60) == []


# ---- days to come


def tiny_zip(tmp_path):
    """A timetable of three trains: one daily, one replaced on 29 December, one that a bus joins."""
    import zipfile

    def bs(uid, lo, hi, days, stp, cat="XX"):
        return f"BSN{uid}{lo}{hi}{days} P{cat}1A00".ljust(79) + stp

    def at(kind, tpl, times):
        return f"{kind}{tpl:<8}{times}".ljust(80)

    def run(a, dep, z, arr):
        return [
            "BX         VTY".ljust(80),
            at("LO", a, f"     {dep}4  "),
            at("LT", z, f"     {arr}7  "),
        ]

    rows = ["HD".ljust(80), bs("A00001", "261201", "270101", "1111111", "P"), *run("NEWST", "0900", "EUSTON", "1030"),
            bs("A00001", "261229", "261229", "0100000", "O"), *run("NEWST", "0905", "EUSTON", "1130"),
            bs("A00001", "261228", "261228", "1000000", "C"),
            bs("A00002", "261201", "270101", "1111111", "P"), *run("NEWST", "0930", "EUSTON", "1050"),
            bs("B00001", "261229", "261229", "0100000", "N", "BR"), *run("BRST", "0700", "NEWST", "0845"),
            bs("A00003", "261201", "270101", "1111111", "P"), *run("NEWST", "2350", "EUSTON", "0110")]  # fmt: skip
    msn = ["/!! Sequence: 1", "/!! Generated: 20/12/2026", "A".ljust(30) + "FILE-SPEC=05"]
    for name, tpl, crs in (("BHAM", "NEWST", "BHM"), ("EUS", "EUSTON", "EUS"), ("BRIS", "BRST", "BRI")):  # fmt: skip
        msn.append(f"A    {name:<30}0{tpl:<7}{crs}   {crs}".ljust(82))
    path = tmp_path / "t.zip"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("X.MCA", "\n".join(rows) + "\n")
        z.writestr("X.ALF", "M=WALK,O=EUS,D=KGX,T=12,S=0001,E=2359,P=4,R=1111111\n")
        z.writestr("X.MSN", "\n".join(msn) + "\n")
    return path


def test_the_right_version_of_a_train_counts_on_each_day(tmp_path):
    from datetime import date

    from rail_risk.passenger import timetable as TT

    TT.build(tiny_zip(tmp_path), tmp_path / "t.sqlite", date(2026, 12, 25))
    t = TT.Timetable(tmp_path / "t.sqlite")
    times = lambda *a: [(j["dep"], j["arr"]) for j in t.plan("BHM", "EUS", *a, lambda *_: 10)]  # noqa: E731
    assert times(date(2026, 12, 27), 0, 700) == [(540, 630), (570, 650)]
    assert times(date(2026, 12, 28), 0, 700) == [(570, 650)]  # cancelled that day
    changed = t.plan("BHM", "EUS", date(2026, 12, 29), 0, 700, lambda *_: 10)
    assert [(j["dep"], j["overtaken"]) for j in changed] == [(545, True), (570, False)]
    assert times(date(2026, 12, 27), 1400, 1500) == [(1430, 1510)]  # over midnight
    mixed = t.plan("BRI", "EUS", date(2026, 12, 29), 0, 700, lambda *_: 10)
    assert [x["bus"] for x in mixed[0]["legs"]] == [True, False] and mixed[0]["arr"] == 650
    assert t.plan("BRI", "EUS", date(2026, 12, 29), 0, 700, lambda *_: None) == []
    walk = t.plan("BHM", "KGX", date(2026, 12, 27), 0, 560, lambda *_: 5)
    assert [(x["how"], x["to"], x["arr"]) for x in walk[0]["legs"]] == [(None, "EUS", 630), ("walk", "KGX", 647)]  # fmt: skip
    back = t.plan("KGX", "BHM", date(2026, 12, 27), 0, 1400, lambda *_: 5)
    assert back == []  # the walk works both ways, but no train goes back


@pytest.mark.parametrize(
    "text,named",
    [("trains tomorrow", "2026-12-26"), ("on boxing day", "2026-12-26"), ("on monday", "2026-12-28"),
     ("29th of december", "2026-12-29"), ("jan 5", "2027-01-05"), ("new year's day", "2027-01-01"),
     ("on friday", None), ("the 9:20 to Euston", None), ("will it march on", None), ("30 february", None)],
)  # fmt: skip
def test_a_day_is_understood(text, named):
    from datetime import date

    from rail_risk.passenger.ask import day_asked

    got = day_asked(text, date(2026, 12, 25))
    assert (got and str(got)) == named


def test_a_missed_train_and_things_we_do_not_know(client):  # noqa: F811
    c = client("08:50")
    page = {"from": "BHM", "to": "EUS"}
    assert "leaves at 10:20" in asked(c, "I missed my train, what do I do?", [], page)["answer"]
    lift = asked(c, "is there step free access at Birmingham New Street", [])
    assert "don't have" in lift["answer"] and "birmingham-new-street" in lift["links"][0]["href"]
    assert "ticket prices" in asked(c, "how much is a ticket to London Euston", [])["answer"]
    assert c.get("/api/ahead?from=BHM&to=EUS&on=2026-12-29").status_code == 503  # none loaded


def test_the_one_after_that_and_other_follow_ups(client, monkeypatch):  # noqa: F811
    from rail_risk.passenger import api as A

    c = client("08:50")
    page = {"from": "BHM", "to": "EUS"}
    first = asked(c, "next train to London Euston", [], page)
    assert first["after"]
    more = c.post("/api/ask", json={"text": "what about the one after that", "page": page, "after": 1}).json()  # fmt: skip
    assert more["answer"].startswith("After that is the 10:20") and more["after"] == first["after"]
    done = c.post("/api/ask", json={"text": "and after that?", "page": page, "after": more["after"]}).json()  # fmt: skip
    assert "can't find another" in done["answer"]
    assert "can't answer" in asked(c, "where is the nearest pub", [])["answer"]
    assert "target" in asked(c, "what is the nearest station", [])["answer"]
    last = asked(c, "last train today", [], page)
    assert last["about"] == "next" and last["answer"].startswith("The last way from Birmingham")
    assert "#/last?from=BHM&to=EUS" in last["links"][0]["href"]
    monkeypatch.setattr(A, "partial", lambda now: True)
    assert (
        "can't say which train is last" in asked(c, "when is the last train?", [], page)["answer"]
    )


def test_a_second_change_is_found_and_has_to_save_time():
    from rail_risk.passenger.timetable import tidy

    def way(dep, arr, n):
        legs = [{"how": None}] * n
        return {"dep": dep, "arr": arr, "legs": legs}

    kept = tidy([way(100, 200, 1), way(100, 195, 3), way(105, 170, 3), way(90, 190, 2)])
    assert [(j["dep"], j["arr"], len(j["legs"])) for j in kept] == [(90, 190, 2), (100, 200, 1), (105, 170, 3)]  # fmt: skip
    assert [j["overtaken"] for j in kept] == [True, True, False]


def test_a_day_to_come_can_be_asked_for_by_arrival(client, tmp_path, monkeypatch):  # noqa: F811
    from datetime import date

    from rail_risk.passenger import api as A
    from rail_risk.passenger import timetable as TT

    path = tmp_path / "t.sqlite"
    TT.build(tiny_zip(tmp_path), path, date(2026, 12, 25))
    c = client("08:50")
    monkeypatch.setattr(A, "TIMETABLE", path)
    ask = {"from": "BHM", "to": "EUS", "on": "2026-12-27"}
    r = c.get("/api/ahead", params={**ask, "by": "11:00"}).json()
    assert [j["departure"][11:16] for j in r["journeys"]] == ["09:30", "09:00"]
    assert c.get("/api/ahead", params={**ask, "by": "09:10"}).json()["journeys"] == []
    assert c.get("/api/ahead", params={**ask, "by": "25:00"}).status_code == 422
    say = lambda text: asked(c, f"{text} on 27 december from Birmingham New Street to London Euston", [])["answer"]  # noqa: E731,E501  # fmt: skip
    assert "leaves at 09:00" in say("first train")
    assert "leaves at 23:50" in say("last train")
    assert "Yes, trains run" in say("are there trains")
    assert "09:30, arriving 10:50" in say("trains at 9:20")
    assert "latest one leaves at 09:30" in say("I need to be there by 11:00")
    assert "can't find a way" in say("I need to be there by 09:10")
    other = "I need to be in London Euston by 11:00 on 27 december from Birmingham New Street"
    assert "latest one leaves at 09:30" in asked(c, other, [])["answer"]


def test_a_bus_and_a_train_make_one_journey(client, monkeypatch):  # noqa: F811
    from rail_risk.passenger import api as A
    from rail_risk.passenger.board import Board

    c = client("08:50")
    now = A.clock().now()

    def stop(crs, seq, arr, dep):
        return {"rid": "B1", "crs": crs, "seq": seq, "arr": arr, "dep": dep, "toc": "VT", "cancelled": 0, "deleted": 0}  # fmt: skip

    ten = A.uk_time("2026-10-08T10:20")
    bus = [stop("COV", 1, None, ten - 3600), stop("BHM", 2, ten - 1500, None)]
    monkeypatch.setattr(Board, "bus_runs", lambda self, crs, ev, *_: [bus] if (crs, ev) == ("COV", "dep") else [])  # fmt: skip
    monkeypatch.setattr(A, "_time_to_change", lambda *_: 10)
    got = A.bus_and_train("COV", "EUS", now, now + 7200, now)
    assert [(x["bus"], x["to"]["crs"]) for x in got[0]["legs"]] == [(True, "BHM"), (False, "EUS")]
    assert got[0]["change"].startswith("change at")
    monkeypatch.setattr(A, "_time_to_change", lambda *_: 26)
    assert A.bus_and_train("COV", "EUS", now, now + 7200, now) == []  # too tight
    assert c is not None


def test_each_company_pays_by_its_own_page():
    share = lambda toc, late: J.claim_rule(toc, toc, late)["share"]  # noqa: E731
    assert share("AW", 20) == {"single": 0.25, "return": 0.125}
    assert share("HT", 20) is None and share("HT", 45) == {"single": 0.5, "return": 0.25}
    assert share("GC", 59) is None and share("GC", 130) == {"single": 0.75, "return": 0.375}
    assert share("TP", 65) == {"single": 1.0, "return": 0.5}
    assert not J.claim_rule("XC", "CrossCountry", 60)["checked"]


def test_a_train_moved_by_a_few_minutes_keeps_its_record(tmp_path):
    import sqlite3

    from rail_risk.passenger.history import History

    con = sqlite3.connect(tmp_path / "h.sqlite")
    con.executescript(
        "CREATE TABLE days (i INTEGER PRIMARY KEY, day TEXT);"
        "CREATE TABLE history (crs TEXT, hm TEXT, toc TEXT, headcode TEXT, days BLOB);"
        "INSERT INTO history VALUES ('EUS', '10:54', 'VT', '1B31', NULL);"
    )
    con.commit()
    h = History(tmp_path / "h.sqlite")
    assert h.usual_time("EUS", "10:55", "VT", "1B31") == "10:54"
    assert h.usual_time("EUS", "11:10", "VT", "1B31") is None
    assert h.usual_time("EUS", "10:55", "LM", "1B31") is None


def test_a_journey_of_another_day_opens_with_every_stop(client, tmp_path, monkeypatch):  # noqa: F811
    from datetime import date

    from rail_risk.passenger import api as A
    from rail_risk.passenger import timetable as TT

    path = tmp_path / "t.sqlite"
    TT.build(tiny_zip(tmp_path), path, date(2026, 12, 25))
    c = client("08:50")
    monkeypatch.setattr(A, "TIMETABLE", path)
    monkeypatch.setattr(A, "_time_to_change", lambda *_: 10)
    A._days_planned.clear()
    ask = {"from": "BRI", "to": "EUS", "on": "2026-12-29"}
    j = c.get("/api/ahead", params={**ask, "at": "00:00"}).json()["journeys"][0]
    r = c.get("/api/ahead/journey", params={**ask, "id": j["id"]}).json()["journey"]
    assert [len(x["stops"]) for x in r["legs"]] == [2, 2] and all(s["ridden"] for x in r["legs"] for s in x["stops"])  # fmt: skip
    assert r["legs"][0]["wait_min"] == 45 and r["legs"][0]["needed_min"] == 10
    ics = c.get("/api/ahead/journey.ics", params={**ask, "id": j["id"]})
    assert "DTSTART:20261229T070000Z" in ics.text and ics.headers["content-type"].startswith("text/calendar")  # fmt: skip
    assert all(len(x.encode()) <= 75 for x in ics.text.split("\r\n"))
    assert c.get("/api/ahead/journey", params={**ask, "id": "1-2-XX"}).status_code == 404
    assert c.get("/api/ahead", params={**ask, "at": "00:00", "direct": True}).json()["journeys"] == []  # fmt: skip
    A._days_planned.clear()


def test_a_bus_opens_with_its_stops(client):  # noqa: F811
    c = client("08:50")
    b = c.get("/api/trains", params={"from": "BHM", "to": "EUS"}).json()["buses"][0]
    r = c.get(f"/api/bus/{b['rid']}").json()
    assert r["stops"][0]["name"] == "Birmingham New Street" and r["stops"][-1]["crs"] == "EUS"
    assert c.get("/api/bus/202610089999999").status_code == 404


def test_a_ticket_says_where_its_train_is_and_finds_it_again_on_the_day(client):  # noqa: F811
    c = client("08:50")
    t = c.get("/api/trains", params={"from": "BHM", "to": "EUS"}).json()["trains"][0]
    leg = c.get("/api/ticket", params={"leg": f"{t['rid']}.BHM.EUS"}).json()["legs"][0]
    assert (
        leg["departure"]["planned"] == t["departure"]["planned"] and leg["toc"] and not leg["bus"]
    )
    assert leg["stops"][0]["name"] == "Birmingham New Street" and leg["stops"][-1]["arrival"]
    ask = {"from": "BHM", "to": "EUS", "dep": t["departure"]["planned"]}
    assert c.get("/api/ticket/find", params=ask).json() == {"rid": t["rid"], "loaded": True}
    assert c.get("/api/ticket/find", params={**ask, "dep": "2026-10-20T09:00"}).json() == {"rid": None, "loaded": False}  # fmt: skip
    assert c.get("/api/ticket", params={"leg": f"{t['rid']}.EUS.BHM"}).status_code == 404
    assert c.get("/api/ticket", params={"leg": "nonsense"}).status_code == 422
    b = c.get("/api/trains", params={"from": "BHM", "to": "EUS"}).json()["buses"][0]
    bus = c.get("/api/ticket", params={"leg": f"{b['rid']}.BHM.EUS"}).json()["legs"][0]
    assert bus["bus"] and bus["departure"]["status"] == "scheduled"
    find = {**ask, "dep": b["departure"], "bus": True}
    assert c.get("/api/ticket/find", params=find).json()["rid"] == b["rid"]


def test_a_refund_can_be_tried_for_any_delay(client):  # noqa: F811
    c = client("08:50")
    ask = lambda late: c.get("/api/refund-rule", params={"toc": "VT", "late": late}).json()  # noqa: E731,E501  # fmt: skip
    assert ask(0)["share"] is None and ask(20)["share"]["single"] == 0.25
    assert ask(65)["share"]["single"] == 1.0
    assert not c.get("/api/refund-rule", params={"toc": "SR", "late": 40}).json()["checked"]


def test_a_route_can_go_through_a_station_or_keep_away_from_it(tmp_path):
    from datetime import date

    from rail_risk.passenger import timetable as TT

    path = tmp_path / "t.sqlite"
    TT.build(tiny_zip(tmp_path), path, date(2026, 12, 25))
    t, on = TT.Timetable(path), date(2026, 12, 29)
    plan = lambda way=None: t.plan("BRI", "EUS", on, 0, 1500, lambda *_: 10, way)  # noqa: E731
    through = plan()[0]["legs"][0]["to"]
    assert plan(f"via-{through}") == plan() and plan(f"avoid-{through}") == []
    assert plan("via-MAN") == [] and plan("avoid-MAN") == plan()


def test_a_train_can_be_asked_about_by_its_number(client, monkeypatch):  # noqa: F811
    c = client("09:07")
    monkeypatch.setattr(A.board(), "numbered", lambda number, days, now: [OUT] if number == "1A01" else [], raising=False)  # fmt: skip
    r = asked(c, "where is 1a01", [])
    assert r["answer"].startswith("1A01 is the 10:20") and r["page"]["mine"] == OUT
    assert "Euston" in asked(c, "when will 1A01 arrive", [])["answer"]
    assert "can't find a train numbered 1A99" in asked(c, "why is 1A99 late", [])["answer"]
    assert "on the day it runs" in asked(c, "where is 1A01 tomorrow", [])["answer"]


def test_trains_that_share_a_number_are_told_apart(client):  # noqa: F811
    c = client("09:07")
    r = asked(c, "why is 1A01 late", [])  # every train of the made-up day has this number
    assert r["again"] == "why" and 1 < len(r["choices"]) <= 6
    then = asked(c, r["choices"][0], [], again=r["again"])
    assert "reason" in then["answer"] or "because" in then["answer"]
    # the places named, or the ticket held, settle it without asking
    assert asked(c, "where is 1A01 from Birmingham to Euston", [])["page"]["mine"] == OUT
    assert asked(c, "where is 1A01", [TWO])["page"]["mine"] == OUT


HOME = {"mine": None, "from": "EUS", "to": "BHM", "dep": None, "type": "return", "price": 80, "ref": "AB2CD3",
        "part": "back", "opens": "2026-10-08", "until": "2026-11-08"}  # fmt: skip
GOING = {**TWO, "ref": "AB2CD3", "part": "out", "type": "return"}


def test_the_way_back_on_a_return_ticket_can_be_asked_about(client):  # noqa: F811
    c = client("09:07")
    r = asked(c, "how long is my open return valid", [GOING, HOME])
    assert "8 November" in r["answer"] and "Euston" in r["answer"]
    r = asked(c, "when is my train back", [GOING, HOME])
    assert (r["page"]["from"], r["page"]["to"]) == ("EUS", "BHM")
    # without the word back, the train they're booked on is the one meant
    assert asked(c, "where is my train", [GOING, HOME])["page"]["mine"] == OUT
    late = asked(c, "train back tomorrow", [{**HOME, "until": "2026-10-08"}])
    assert "outside your ticket" in late["answer"]
    gone = asked(c, "next train", [{**HOME, "opens": "2026-10-01", "until": "2026-10-02"}])
    assert "any more" in gone["answer"]


def test_a_ticket_is_known_by_its_booking_reference(client):  # noqa: F811
    c = client("09:07")
    other = {**ONE, "ref": "ZZ2ZZ3"}
    assert asked(c, "ab2cd3", [GOING, HOME, other])["page"]["mine"] == OUT
    r = asked(c, "can I get a refund for ZZ2ZZ3", [GOING, HOME, other])
    assert "6 minutes late" in r["answer"]


def test_the_ticket_in_use_is_the_one_meant(client):  # noqa: F811
    r = asked(client("09:07"), "when will I arrive", [ONE, {**TWO, "current": True}])
    assert r["page"]["mine"] == OUT and r["answer"].startswith("For the 10:20")


def test_a_ticket_needs_a_train_or_days(client):  # noqa: F811
    bad = {**HOME, "until": None}
    c = client("09:07")
    assert c.post("/api/ask", json={"text": "next", "tickets": [bad]}).status_code == 422


def test_a_time_without_am_or_pm_is_the_nearest_one():
    from rail_risk.passenger import ask as K

    assert K.read("the 7:15 back", []).half and K.read("the 7:15 back", []).clock == "07:15"
    assert not K.read("the 07:15 back", []).half and not K.read("the 7:15 pm", []).half

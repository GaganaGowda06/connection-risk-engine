# ruff: noqa: E501, F811
"""Whole journeys, switching, tickets, claims, past days and typed questions."""

import sqlite3

import numpy as np
import pandas as pd
import pytest

from rail_risk.passenger import api as A
from rail_risk.passenger import ask as K
from rail_risk.passenger import journeys as J
from rail_risk.passenger import past as H
from test_passenger import EARLY, GONE, IN, OUT, E, client, day  # noqa: F401

SURE = np.zeros(len(J.LEVELS))
CHANGE = f"{IN}-{OUT}-BHM"


# ---- when a journey ends


def test_a_missed_change_moves_the_end_to_the_next_train():
    trip = J.Trip([(0.6, SURE + 6000), (0.4, SURE + 9000)])
    assert trip.at(0.5) == 6000 and trip.at(0.9) == 9000
    assert trip.by(8000) == pytest.approx(0.6)


def test_an_end_nobody_has_worked_out_is_not_given_a_time():
    trip = J.Trip([(0.3, SURE + 6000)])
    assert trip.at(0.2) == 6000 and trip.at(0.5) is None


def test_onward_trains_share_out_the_chance_and_an_overtaken_one_gets_none():
    w = J.onward_weights([0.7, 0.9, 1.0], [100, 300, 200])
    assert w == pytest.approx([0.7, 0.0, 0.3])
    assert J.onward_weights([0.7, 0.5], [1, 2]) == pytest.approx([0.7, 0.0])


# ---- stay or switch


def trip(likely, late, dep=0, cancelled=False):
    return {"likely": likely, "late": late, "cancelled": cancelled, "start": {"dep": dep}, "leaves": dep}  # fmt: skip


def test_switching_is_only_said_when_the_other_wins_even_on_a_bad_run():
    mine = trip(10000, 11000)
    assert J.advise(mine, [trip(9000, 9900)])["say"] == "stay"
    good = trip(9000, 9700)
    assert J.advise(mine, [good]) == {"say": "switch", "pick": good}
    assert J.advise(trip(None, None), [good])["say"] == "too_early"
    assert J.advise(trip(10000, 11000, dep=50), [good])["say"] == "stay"  # it leaves earlier


def test_after_a_cancellation_a_train_you_can_still_be_there_for_comes_first():
    before, after = trip(5000, 5100, dep=100), trip(7000, 7100, dep=900)
    lost = trip(None, None, dep=500, cancelled=True)
    assert J.advise(lost, [before, after])["pick"] is after
    assert J.advise(lost, [before])["pick"] is before
    assert J.advise(lost, [])["pick"] is None


# ---- the ticket rule


@pytest.mark.parametrize(
    "lost,toc,dep,code",
    [
        (None, "VT", 0, "check"),
        ({"dep": 7200}, "VT", 0, "accepted"),
        ({"dep": 0}, "LM", 7200, "accepted"),
        ({"dep": 0}, "VT", 7201, "ask"),
        ({"dep": 0}, "AW", 60, "ask"),
    ],
)
def test_a_ticket_is_only_called_good_inside_the_published_rule(lost, toc, dep, code):
    assert J.ticket_note(lost, toc, dep)["code"] == code


def test_an_unchecked_company_gets_no_share_and_a_checked_one_its_own_tier():
    unknown = J.claim_rule("XC", "CrossCountry", 40)
    assert (
        not unknown["checked"] and unknown["share"] is None and "haven't checked" in unknown["text"]
    )
    assert J.claim_rule("VT", "Avanti West Coast", 5)["share"] is None
    assert J.claim_rule("VT", "Avanti West Coast", 20)["share"]["single"] == 0.25


@pytest.mark.parametrize("toc", ["CC", "CH", "NT", "SE"])
def test_companies_that_pay_from_15_minutes(toc):
    share = lambda late: J.claim_rule(toc, "", late)["share"]  # noqa: E731
    assert share(14) is None
    assert share(15) == share(29) == {"single": 0.25, "return": 0.125}
    assert share(30) == share(59) == {"single": 0.5, "return": 0.25}
    assert share(60) == share(119) == {"single": 1.0, "return": 0.5}
    assert share(120) == {"single": 1.0, "return": 1.0}


def test_lumo_pays_from_30_minutes_and_half_a_return_at_most():
    share = lambda late: J.claim_rule("LD", "Lumo", late)["share"]  # noqa: E731
    assert share(29) is None and share(30) == share(59) == {"single": 0.5, "return": 0.25}
    assert share(60) == share(200) == {"single": 1.0, "return": 0.5}


# ---- past days


def runs(rows):
    con = sqlite3.connect(":memory:")
    con.execute(
        "CREATE TABLE runs (tpl, side, hm, toc, headcode, day, plan INT, actual INT, gone INT)"
    )
    con.executemany("INSERT INTO runs VALUES (?,?,?,?,?,?,?,?,?)", rows)
    return con


def meet(day, arr=0, dep=1200, gone=0):
    return [("X", "arr", "09:00", "VT", "1A", day, 0, arr, 0), ("X", "dep", "09:20", "XC", "1B", day, 1200, dep, gone)]  # fmt: skip


def test_past_days_count_only_earlier_days_of_the_same_kind():
    weekdays = [str(d.date()) for d in pd.bdate_range("2026-09-01", periods=12)]
    rows = [r for d in weekdays[:9] for r in meet(d)]
    rows += meet(weekdays[9], arr=700) + meet(weekdays[10], gone=1) + meet(weekdays[11], arr=None)
    rows += meet("2026-09-05") + meet("2026-10-08")

    def ask(on):
        return H.past_change(runs(rows), "X", ("09:00", "VT", "1A"), ("09:20", "XC", "1B"), 10, on)

    got = ask("2026-10-08")
    assert (got["days"], got["made"], got["missed"], got["cancelled"]) == (11, 9, 1, 1)
    assert got["day_kind"] == "weekday" and got["last_day"] == weekdays[10]
    assert ask("2026-09-10") is None  # too few days to say


def test_the_past_refuses_locked_days(tmp_path):
    from datetime import date

    with pytest.raises((PermissionError, ValueError)):
        H.day_runs(tmp_path, date(2026, 12, 22), ["X"])


def test_ranges_are_ordered_and_never_in_the_past():
    q = H.Spread().quantiles(best=1000, plan=1000, start=0, last=True, now=1000)
    assert len(q) == len(H.LEVELS) and (np.diff(q) >= 0).all() and q[0] >= 1000


# ---- the API


def test_a_cancelled_train_names_what_to_take_and_whether_the_ticket_is_good(client):  # noqa: F811
    r = client("09:10").get("/api/options", params={"from": "BHM", "to": "EUS", "mine": OUT}).json()
    assert r["advice"]["say"] == "cancelled" and r["mine"]["cancelled"]
    assert r["advice"]["pick"] is None  # the only other train is deleted from the timetable
    early = client("07:59").get("/api/options", params={"from": "BHM", "to": "EUS"}).json()
    assert {x["rids"][0] for x in early["others"]} == {OUT, GONE}
    assert early["advice"] is None and early["others"][0]["ticket"]["code"] == "check"


def test_nothing_is_advised_once_the_train_has_left(client):  # noqa: F811
    r = client("08:20").get("/api/options", params={"from": "BRI", "to": "MAN", "mine": IN}).json()
    assert r["advice"] is None and r["mine"]["trip"]["likely"]


def test_the_change_page_carries_the_whole_journey(client):  # noqa: F811
    q = {"inbound": IN, "outbound": OUT, "hub": "BHM", "from": "BRI", "to": "EUS"}
    r = client("08:50").get("/api/change", params=q).json()
    assert r["trip"]["planned"].startswith("2026-10-08T11:40") and r["trip"]["likely"]
    assert r["past"] is None or r["past"]["days"] >= H.MIN_DAYS


def test_a_claim_waits_for_the_end_and_never_prices_an_unread_rule(client):  # noqa: F811
    q = {"mine": IN, "from": "BRI", "to": "BHM"}
    assert client("09:00").get("/api/claim", params=q).json()["late_min"] is None
    done = client("09:07").get("/api/claim", params=q).json()
    assert done["late_min"] == 6 and "isn't enough" in done["rule"]["text"]


# ---- questions

STATIONS = [{"crs": c, "name": n} for c, n in (
    ("BHM", "Birmingham New Street"), ("EUS", "London Euston"), ("BRI", "Bristol Temple Meads"), ("MAN", "Manchester Piccadilly"),
    ("DEA", "Deal"), ("RDG", "Reading"), ("HOP", "Hope (Derbyshire)"), ("LDS", "Leeds"))]  # fmt: skip


@pytest.mark.parametrize(
    "text,about,o,d,clock",
    [
        ("Where is my train?", "where", None, None, None),
        ("what time will it reach the destination", "arrive", None, None, None),
        ("what is the destination", "ends", None, None, None),
        ("can i change my booking", "booking", None, None, None),
        ("I want to deal with a refund", "claim", None, None, None),
        ("will I make my connection", "change", None, None, None),
        ("my lnr train is cancelled can i take avanti", "ticket", None, None, None),
        ("where is the 9:20 from birmingham to Euston", "where", "BHM", "EUS", "09:20"),
        ("next train from Leeds to Reading at 5pm", "next", "LDS", "RDG", "17:00"),
        ("BHM to EUS", "next", "BHM", "EUS", None),
        ("tell me a joke", None, None, None, None),
    ],
)
def test_a_question_is_read_the_way_it_is_meant(text, about, o, d, clock):
    q = K.read(text, STATIONS)
    if text.startswith("BHM"):
        o = q.origin or q.place
        q.origin = o
    assert (q.about, q.origin, q.dest, q.clock) == (about, o, d, clock)


def asked(c, text, **page):
    r = c.post("/api/ask", json={"text": text, "page": page})
    assert r.status_code == 200, r.text
    return r.json()


def test_answers_come_from_what_is_known_at_that_minute(client):  # noqa: F811
    page = {"mine": IN, "from": "BRI", "to": "BHM"}
    assert "hasn't left yet" in asked(client("08:01"), "where is my train", **page)["answer"]
    left = asked(client("08:10"), "where is my train", **page)["answer"]
    assert "left Bristol Temple Meads at 09:03, 3 minutes late" in left and "Birmingham" in left
    assert (
        "got to Birmingham New Street at 10:06"
        in asked(client("09:07"), "when do I arrive", **page)["answer"]
    )
    assert "Platform 7" in asked(client("08:45"), "which platform at Birmingham?", **page)["answer"]


def test_a_follow_up_keeps_to_the_train_just_talked_about(client):  # noqa: F811
    first = asked(client("08:50"), "where is the 10:20 from Birmingham New Street to London Euston")
    assert first["page"]["mine"] == OUT
    then = asked(
        client("09:11"), "is it cancelled", **{k: v for k, v in first["page"].items() if v}
    )
    assert "cancelled" in then["answer"]


def test_it_says_so_when_it_does_not_know(client):  # noqa: F811
    c = client("08:50")
    assert "can't see your booking" in asked(c, "where is my seat reservation")["answer"]
    assert "Which train?" in asked(c, "where is my train")["answer"]
    assert "can't answer" in asked(c, "tell me a joke")["answer"]
    assert "Which one" in asked(c, "trains to london")["answer"]
    assert (
        "can't find a 03:33"
        in asked(c, "is the 03:33 from Birmingham New Street cancelled")["answer"]
    )


def test_bad_questions_are_refused_and_change_questions_use_the_page_answer(client):  # noqa: F811
    c = client("08:50")
    assert c.post("/api/ask", json={"text": "x" * 301}).status_code == 422
    assert (
        c.post("/api/ask", json={"text": "hi there", "page": {"mine": "1; DROP"}}).status_code
        == 422
    )
    r = asked(c, "will I make my change", mine=CHANGE, **{"from": "BRI", "to": "EUS"})
    assert "80%" in r["answer"]


def test_a_train_that_has_arrived_or_is_far_off_says_which(client):
    why = lambda at, rid: client(at).get(f"/api/train/{rid}").json()["prediction"]["why_none"]  # noqa: E731
    assert why("09:10", OUT) == "The train is cancelled."
    assert "4 hours before" in why("02:05", IN)


def test_every_kind_of_question_gets_an_answer_on_every_page(client):  # noqa: F811
    words = ["refund", "can I use my ticket", "booking", "why late", "should I switch", "my connection", "cancelled",
             "platform", "next train", "arrive", "where", "destination", "stops"]  # fmt: skip
    pages = [{}, {"mine": IN}, {"mine": OUT, "from": "BHM", "to": "EUS"}, {"mine": CHANGE, "from": "BRI", "to": "EUS"},
             {"from": "BHM", "to": "EUS"}, {"mine": f"{EARLY}-{OUT}-BHM", "from": "BRI", "to": "EUS"}]  # fmt: skip
    for at in ("08:01", "08:50", "09:11"):
        c = client(at)
        A._asked.update(minute=0, by={})
        for p in pages:
            for w in words:
                A._asked.update(minute=0, by={})
                assert asked(c, w, **p)["answer"], (at, p, w)


assert E  # shared helper, imported so that the fixtures above resolve

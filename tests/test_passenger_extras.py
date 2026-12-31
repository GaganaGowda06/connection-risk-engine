# ruff: noqa: E501, F811
"""Usual platforms, extra time at a change, rights and help, a calendar entry, a route of your own."""

import sqlite3
from datetime import date, timedelta
from pathlib import Path

import pytest

from rail_risk.ingest.mct import MctError
from rail_risk.passenger import api as A
from rail_risk.passenger import platforms as L
from rail_risk.passenger import push as N
from rail_risk.passenger import rights as W
from test_passenger import DAY, IN, OUT, client, day  # noqa: F401

STATIC = Path(A.STATIC)


def usual_file(path, rows, days):
    con = sqlite3.connect(path)
    L._tables(con)
    con.executemany("INSERT INTO days VALUES (?,?)", [(i, str(d)) for i, d in enumerate(days)])
    con.executemany(
        "INSERT INTO used VALUES (?,?,?,?,?,?)",
        [(*r[:5], L._blob(sum(1 << i for i in r[5]))) for r in rows],
    )
    con.commit()
    con.close()


def test_a_platform_is_only_said_when_it_was_used_often_enough():
    assert L.pick({"7": 4}) is None  # too few days
    assert L.pick({"7": 3, "8": 3}) is None
    assert L.pick({"7": 8, "8": 2}) == {"platform": "7", "used": 8, "days": 10}


def test_only_earlier_and_recent_days_count(tmp_path):
    on = date(2026, 10, 8)
    days = [on - timedelta(days=60), *(on - timedelta(days=n) for n in (6, 5, 4, 3, 2, 1)), on]
    usual_file(
        tmp_path / "p.sqlite",
        [("X", "09:20", "VT", "1A00", "3", range(1, 7)), ("X", "09:20", "VT", "1A00", "9", (0, 7))],
        days,
    )
    p = L.Platforms(tmp_path / "p.sqlite")
    assert p.of_train("VT", "1A00", [("X", "09:20"), ("X", "10:20")], str(on)) == [
        {"platform": "3", "used": 6, "days": 6},
        None,
    ]


def test_the_usual_platform_fills_in_until_a_real_one_is_given(client, tmp_path, monkeypatch):
    c = client("08:20")
    now = A.clock().now()
    t = A.known_train(OUT, now)
    old = [date.fromisoformat(str(DAY)) - timedelta(days=n) for n in range(8, 0, -1)]
    rows = [
        (
            k["tpl"],
            A.iso(k["dep"] if k["dep"] else k["arr"])[11:16],
            t["toc"],
            t["headcode"],
            "4",
            range(8),
        )
        for k in t["calls"]
    ]
    usual_file(tmp_path / "p.sqlite", rows, old)
    monkeypatch.setattr(A, "PLATFORMS", tmp_path / "p.sqlite")
    monkeypatch.setattr(A, "_trains", {})
    first = c.get(f"/api/train/{OUT}").json()["calls"][0]["departure"]
    assert first["platform"] is None and first["usual_platform"] == {
        "platform": "4",
        "used": 8,
        "days": 8,
    }
    said = c.post(
        "/api/ask",
        json={"text": "what platform", "page": {"mine": OUT, "from": "BHM", "to": "EUS"}},
    ).json()["answer"]
    assert "usually platform 4" in said and "8 of the last 8" in said
    c = client("08:50")
    monkeypatch.setattr(A, "PLATFORMS", tmp_path / "p.sqlite")
    first = c.get(f"/api/train/{OUT}").json()["calls"][0]["departure"]
    assert first["platform"] == "3" and first["usual_platform"] is None


def test_a_finished_day_is_added_once(day, tmp_path):
    usual_file(tmp_path / "p.sqlite", [], [])
    con = sqlite3.connect(day / "board.sqlite")
    cols = [r[1] for r in con.execute("PRAGMA table_info(events)")]
    con.close()
    assert {"tpl", "arr", "dep", "plat", "t"} <= set(cols)
    when = date.fromisoformat(str(DAY))
    assert L.add_day(day / "board.sqlite", when, tmp_path / "p.sqlite") > 0
    assert L.add_day(day / "board.sqlite", when, tmp_path / "p.sqlite") == 0
    con = sqlite3.connect(tmp_path / "p.sqlite")
    assert con.execute("SELECT plat FROM used WHERE tpl = 'NEWST' AND hm = '10:05'").fetchall() == [
        ("7",)
    ]  # the last one given


def test_a_station_page_opens_without_the_change_times(client, monkeypatch):
    c = client("08:45")
    assert c.get("/api/board?station=BHM").json()["station"]["change_min"] == 12

    def missing(*a):
        raise MctError("not found")

    monkeypatch.setattr(A, "official_minutes", missing)
    b = c.get("/api/board?station=BHM").json()
    assert b["trains"] and b["station"]["change_min"] is None
    with pytest.raises(MctError):  # a change is never worked out without them
        A.minutes_needed("BHM", "XC", "VT")


def test_extra_time_is_added_to_the_official_time_and_forgotten_afterwards(client):
    c = client("08:20")
    ask = f"inbound={IN}&outbound={OUT}&hub=BHM&from=BRI&to=EUS"
    assert c.get(f"/api/change?{ask}").json()["minutes_needed"] == 12
    more = c.get(f"/api/change?{ask}&extra=5").json()
    assert more["minutes_needed"] == 17 and more["extra_min"] == 5
    tight = c.get(f"/api/change?{ask}&extra=10").json()  # 20 minutes between them, 22 asked for
    assert tight["chance_of_making_it"] is None and "you asked for 22" in tight["why_none"]
    assert c.get(f"/api/change?{ask}&extra=999").json()["extra_min"] == A.MOST_EXTRA
    assert c.get(f"/api/change?{ask}&extra=x").json()["extra_min"] == 0
    assert c.get(f"/api/change?{ask}").json()["extra_min"] == 0
    c = client("07:50")
    found = lambda e: len(c.get(f"/api/changes?from=BRI&to=EUS{e}").json()["changes"])  # noqa: E731
    assert found("") > found("&extra=30")


def test_an_older_alerts_file_gets_the_extra_column(tmp_path):
    con = sqlite3.connect(tmp_path / "f.sqlite")
    con.execute(
        "CREATE TABLE follows (id TEXT PRIMARY KEY, endpoint TEXT, p256dh TEXT, auth TEXT, mine TEXT, origin TEXT, dest TEXT, told TEXT DEFAULT '[]', until REAL, tries INT DEFAULT 0)"
    )
    con.commit()
    con.close()
    cols = {r["name"] for r in N.store(tmp_path / "f.sqlite").execute("PRAGMA table_info(follows)")}
    assert "extra" in cols


@pytest.mark.parametrize(("text", "topic"), [
    ("I'm stranded at Crewe", "stranded"), ("the last train got cancelled, can I get a hotel", "stranded"),
    ("what are my rights if my train is cancelled", "cancelled"), ("can I get a wheelchair ramp", "assist"),
    ("someone is harassing me", "police"), ("I left my bag on the train", "lost"),
    ("can I take my bike", "bike"), ("they rejected my claim", "complaint"), ("how many suitcases can I bring", "luggage"),
    ("when is the next train to Euston", None), ("is my train cancelled", None), ("what platform", None), ("is my train late", None),
    ("what time is the last train", None), ("how much money do I get back", None),
])  # fmt: skip
def test_a_question_finds_its_right(text, topic):
    got = W.about(text)
    assert (got and got["id"]) == topic


def test_every_right_has_a_safe_source_and_the_chat_gives_it(client):
    c = client("08:20")
    d = c.get("/api/help").json()
    assert all(t["url"].startswith("https://") and t["text"] and t["title"] for t in d["topics"])
    r = c.post("/api/ask", json={"text": "I'm stranded and can't get home"}).json()
    assert "somewhere to stay" in r["answer"] and r["links"][0]["href"] == "#/home"
    r = c.post("/api/ask", json={"text": "someone is harassing me on the train"}).json()
    assert "999" in r["answer"] and "61016" in r["answer"]


def test_todays_journey_as_a_calendar_entry(client):
    c = client("08:20")
    r = c.get(f"/api/journey.ics?mine={OUT}&from=BHM&to=EUS")
    assert (
        r.status_code == 200
        and "DTSTART:20261008T092000Z" in r.text
        and "DTEND:20261008T104000Z" in r.text
    )
    assert c.get("/api/journey.ics?mine=x&from=BHM&to=EUS").status_code == 422


def test_the_pages_are_kept_for_when_there_is_no_signal():
    assert '"extra.js"' in (STATIC / "sw.js").read_text()
    app = (STATIC / "app.js").read_text()
    for path in ("/settings", "/help", "/home", "/meet"):
        assert f'path === "{path}"' in app


@pytest.mark.parametrize(("text", "way"), [
    ("trains from Bristol Temple Meads to London Euston avoiding Manchester Piccadilly", "avoid-MAN"),
    ("trains from Bristol Temple Meads to London Euston via Manchester Piccadilly", "via-MAN"),
    ("trains from Bristol Temple Meads to London Euston without going through Manchester Piccadilly", "avoid-MAN"),
])  # fmt: skip
def test_the_chat_goes_round_or_through_a_station(client, monkeypatch, text, way):
    from rail_risk.passenger import today as Y

    seen = []
    monkeypatch.setattr(Y, "more_ways", lambda *a: seen.append(a[-1]) or [])
    r = client("08:20").post("/api/ask", json={"text": text}).json()
    assert seen == [way] and "Manchester Piccadilly" in r["answer"]

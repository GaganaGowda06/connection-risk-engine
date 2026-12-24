# ruff: noqa: E501
"""The passenger site's clock, board and API on a small made-up day."""

import json
import sqlite3
from datetime import date

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from fastapi.testclient import TestClient

from rail_risk.passenger import api as A
from rail_risk.passenger import board as B
from rail_risk.passenger.clock import Clock, parse_utc
from rail_risk.serving import provenance as PV

DAY = date(2026, 10, 8)
IN, OUT, GONE = "202610080000001", "202610080000002", "202610080000003"


def T(hhmm: str, sec: int = 0) -> pd.Timestamp:
    return pd.Timestamp(f"2026-10-08 {hhmm}:{sec:02d}", tz="UTC")


def E(hhmm: str) -> int:
    return int(T(hhmm).timestamp())


def write(root, table, rows, split="train_pool"):
    df = pd.DataFrame(rows).assign(split=split)
    for c in df.columns:
        if c in ("message_time", "pt_arr", "pt_dep", "est", "actual"):
            df[c] = pd.to_datetime(df[c], utc=True).astype("datetime64[us, UTC]")
    d = root / table / f"service_date={DAY}"
    d.mkdir(parents=True)
    pq.write_table(pa.Table.from_pandas(df, preserve_index=False), d / "x.parquet")


def sched(rid, seen="02:00", **k):
    base = {"rid": rid, "toc": "VT", "train_id": "1A01", "train_cat": "XX", "is_passenger": True,
            "is_active": True, "deleted": False, "cancel_reason": None, "message_time": T(seen)}  # fmt: skip
    return {**base, **k}


def point(rid, seq, tpl, arr=None, dep=None, seen="02:00", cancelled=False):
    return {"rid": rid, "seq": seq, "tpl": tpl, "pt_arr": arr and T(arr), "pt_dep": dep and T(dep),
            "cancelled": cancelled, "message_time": T(seen)}  # fmt: skip


def upd(rid, tpl, event, seen, arr=None, dep=None, **k):
    base = {"rid": rid, "tpl": tpl, "event": event, "pt_arr": arr and T(arr), "pt_dep": dep and T(dep),
            "est": None, "actual": None, "delayed": False, "plat": None, "plat_suppressed": False,
            "suppressed": False, "actual_removed": False, "message_time": seen}  # fmt: skip
    return {**base, **k}


def make_day(root, split="train_pool"):
    write(root, "schedules", [
        sched(IN), sched(OUT), sched(GONE), sched(GONE, "08:00", deleted=True),
        sched("202610080000009", train_cat="BR"),
    ], split)  # fmt: skip
    write(root, "schedule_points", [
        point(IN, 0, "BRST", dep="08:00"), point(IN, 5, "NEWST", arr="09:00", dep="09:05"),
        point(IN, 9, "MANC", arr="10:30"),
        point(OUT, 0, "NEWST", dep="09:20"), point(OUT, 9, "EUSTON", arr="10:40"),
        point(OUT, 0, "NEWST", dep="09:20", seen="09:10", cancelled=True),
        point(OUT, 9, "EUSTON", arr="10:40", seen="09:10", cancelled=True),
        point(GONE, 0, "NEWST", dep="09:30"), point(GONE, 9, "EUSTON", arr="10:50"),
        point("202610080000009", 0, "NEWST", dep="09:25"),
    ], split)  # fmt: skip
    write(root, "stop_updates", [
        upd(IN, "BRST", "dep", T("08:03", 20), dep="08:00", actual=T("08:03")),
        upd(IN, "NEWST", "arr", T("08:10"), arr="09:00", dep="09:05", est=T("09:04"), plat="5"),
        upd(IN, "NEWST", "arr", T("08:40"), arr="09:00", dep="09:05", est=T("09:04"), plat="7"),
        upd(IN, "NEWST", "arr", T("08:41"), arr="09:00", dep="09:05", est=T("09:04"), plat="7"),
        upd(IN, "NEWST", "arr", T("09:06", 30), arr="09:00", dep="09:05", actual=T("09:06"), plat="7"),
        upd(IN, "MANC", "arr", T("08:20"), arr="10:30", delayed=True, plat="1", plat_suppressed=True),
        upd(OUT, "NEWST", "dep", T("08:30"), dep="09:20", est=T("09:20"), plat="3"),
    ], split)  # fmt: skip
    pq.write_table(
        pa.table({
            "tiploc": ["BRST", "NEWST", "MANC", "EUSTON"], "crs": ["BRI", "BHM", "MAN", "EUS"],
            "station_name": ["Bristol Temple Meads", "Birmingham New Street", "Manchester Piccadilly",
                             "London Euston"],
            "naptan_name": [None, None, None, None],
        }), root / "st.parquet",
    )  # fmt: skip


@pytest.fixture
def day(tmp_path):
    make_day(tmp_path)
    B.build(tmp_path, [DAY], tmp_path / "board.sqlite", tmp_path / "st.parquet", 1)
    return tmp_path


@pytest.fixture
def client(day, monkeypatch):
    con = sqlite3.connect(day / "ledger.sqlite")
    con.execute("CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT)")
    con.execute("INSERT INTO meta VALUES ('provenance', ?)", (json.dumps(PV.stamp(None)),))
    pd.DataFrame([
        {"rid": OUT, "route": "bhm-eus", "snap_time": f"2026-10-08 {t}:00", "pt_arr": "2026-10-08 10:40:00",
         "point": p, "final_lo": p - 2, "final_hi": p + 6, "p_late_final": 0.1, "horizon_min": 60, "stale": 0}
        for t, p in (("08:45", 1.0), ("09:05", 4.0))
    ]).to_sql("arrival", con, index=False)  # fmt: skip
    pd.DataFrame([
        {"in_rid": IN, "out_rid": OUT, "hub": "BHM", "snap_time": f"2026-10-08 {t}:00", "p_final": p,
         "mct_min": 12.0, "stale": 0}
        for t, p in (("08:20", 0.2), ("09:05", 0.6))
    ]).to_sql("pair", con, index=False)  # fmt: skip
    con.commit()
    con.close()
    monkeypatch.setattr(A, "BOARD", day / "board.sqlite")
    monkeypatch.setattr(A, "LEDGER", day / "ledger.sqlite")
    monkeypatch.setattr(A, "_local", type("L", (), {})())
    c = TestClient(A.app)

    def at(hhmm):
        s = E(hhmm)
        monkeypatch.setattr(A, "clock", lambda: Clock("replay", s, s + 3600, 0, wall=lambda: 0))
        return c

    return at


# ---- clock


def test_the_replay_moves_minute_by_minute_and_loops():
    t = [100.0]
    c = Clock("replay", E("08:00"), E("09:00"), 100.0, wall=lambda: t[0])
    assert c.now() == E("08:00")
    t[0] += 60
    assert c.now() == E("08:01")
    t[0] += 3600
    assert c.now() == E("08:01")
    stop = Clock("replay", E("08:00"), E("09:00"), 100.0, loop=False, wall=lambda: 1e9)
    assert stop.now() == E("09:00")


def test_workers_with_the_same_settings_agree_and_bad_settings_are_refused():
    env = {"RAIL_REPLAY_START": "2026-10-08T04:00", "RAIL_REPLAY_END": "2026-10-08T23:00",
           "RAIL_REPLAY_ANCHOR": "1000"}  # fmt: skip
    assert Clock.from_env(env) == Clock.from_env(dict(env))
    with pytest.raises(ValueError, match="ANCHOR"):
        Clock.from_env({**env, "RAIL_REPLAY_ANCHOR": ""})
    for bad in ({"speed": 0}, {"end": 0}):
        with pytest.raises(ValueError):
            Clock(**{"mode": "replay", "start": 0, "end": 10, "anchor": 0, **bad})


def test_the_replay_label_names_the_day_and_live_has_none():
    c = Clock("replay", parse_utc("2026-10-07T23:30"), E("09:00"), 0, wall=lambda: 0)
    assert "Thursday 8 October 2026" in c.label() and "not live" in c.label()
    assert Clock("live").label() is None


# ---- board: nothing shows before its message


def test_a_platform_change_and_an_actual_appear_only_after_their_message(day):
    b = B.Board(day / "board.sqlite")

    def stop(now):
        return b.train(IN, now)["calls"][1]

    assert stop(E("08:05"))["arr_plat"] is None
    assert stop(E("08:39"))["arr_plat"] == "5"
    assert stop(E("08:40"))["arr_plat"] == "7"
    assert stop(E("09:06") + 29)["arr_actual"] is None
    assert stop(E("09:06") + 30)["arr_actual"] == E("09:06")


def test_repeats_are_dropped_buses_are_left_out_and_unknown_before_the_schedule(day):
    b = B.Board(day / "board.sqlite")
    n = b.con.execute("SELECT count(*) FROM events WHERE rid = ? AND tpl = 'NEWST'", (IN,))
    assert n.fetchone()[0] == 3
    assert b.train("202610080000009", E("09:00")) is None
    assert b.train(IN, E("01:59")) is None


def test_a_cancellation_and_a_deletion_show_only_once_known(day):
    b = B.Board(day / "board.sqlite")
    assert not b.train(OUT, E("09:09"))["calls"][0]["cancelled"]
    assert b.train(OUT, E("09:10"))["calls"][0]["cancelled"]
    assert b.train(GONE, E("07:59")) is not None and b.train(GONE, E("08:00")) is None


def test_the_last_message_is_never_ahead_of_the_clock(day):
    b = B.Board(day / "board.sqlite")
    assert b.last_message(E("08:03") + 30) is None
    assert b.last_message(E("08:04")) == E("08:04")


def test_the_board_refuses_the_unseen_months(tmp_path):
    make_day(tmp_path, split="fresh_test")
    with pytest.raises(ValueError, match="no readable"):
        B.build(tmp_path, [DAY], tmp_path / "b.sqlite", tmp_path / "st.parquet", 1)
    assert not (tmp_path / "b.sqlite").exists()


# ---- API


def test_search_works_from_any_station_and_hides_unsuitable_trains(client):
    r = client("08:05").get(
        "/api/trains", params={"from": "bri", "to": "BHM", "at": "2026-10-08T09:00"}
    )
    t = r.json()["trains"]
    assert [x["rid"] for x in t] == [IN]
    assert (
        t[0]["departure"]["actual"] == "2026-10-08T09:03:00+01:00"
        and t[0]["departure"]["late_min"] == 3
    )
    r = client("08:05").get("/api/trains", params={"from": "BHM", "to": "BRI"})
    assert r.json()["trains"] == []  # the train goes the other way
    r = client("08:05").get("/api/trains", params={"from": "BHM"}).json()
    assert [x["rid"] for x in r["trains"]] == [IN, OUT]  # the deleted train and the bus are gone


@pytest.mark.parametrize(
    ("params", "code"),
    [({"from": "ZZZ"}, 404), ({"from": "BHM", "to": "BHM"}, 422), ({"from": "B1"}, 422),
     ({"from": "BHM", "at": "2026-13-45T99:99"}, 422), ({"from": "BHM", "at": "2026-03-29T01:30"}, 422)],
)  # fmt: skip
def test_bad_searches_get_a_clear_refusal(client, params, code):
    assert client("08:05").get("/api/trains", params=params).status_code == code


def test_the_forecast_is_the_newest_one_known_and_says_why_when_absent(client):
    def pred(at, rid=OUT):
        return client(at).get(f"/api/train/{rid}").json()["prediction"]

    assert "first forecast" in pred("08:44")["why_none"]
    assert pred("08:45")["items"][0]["likely"] == "2026-10-08T11:41:00+01:00"
    assert pred("09:05")["items"][0]["range80"] == [
        "2026-10-08T11:42:00+01:00",
        "2026-10-08T11:50:00+01:00",
    ]
    assert pred("09:10") == {"items": [], "why_none": "The train is cancelled."}


def test_an_uncovered_route_says_so(client, monkeypatch):
    monkeypatch.setattr(A, "modelled_routes", lambda: frozenset({("KGX", "LDS")}))
    p = client("08:05").get(f"/api/train/{IN}").json()["prediction"]
    assert p["items"] == [] and "not covered" in p["why_none"]


def test_the_change_answer_follows_the_clock(client, monkeypatch):
    monkeypatch.setattr(A, "minutes_needed", lambda *a: 12.0)

    def ask(at):
        q = {"inbound": IN, "outbound": OUT, "hub": "BHM"}
        return client(at).get("/api/change", params=q).json()

    assert ask("08:19")["chance_of_making_it"] is None
    assert ask("08:20")["chance_of_making_it"] == 0.8
    assert ask("09:05")["chance_of_making_it"] == 0.4
    late = ask("09:10")
    assert late["chance_of_making_it"] is None and "cancelled" in late["why_none"]
    r = client("08:20").get("/api/change", params={"inbound": IN, "outbound": OUT, "hub": "MAN"})
    assert r.status_code == 422


def test_status_labels_the_replay_and_flags_silence(client):
    s = client("08:42").get("/api/status").json()
    assert s["stale"] is False and "Replay of" in s["label"]
    s = client("08:59").get("/api/status").json()
    assert s["stale"] is True and "18 minutes" in s["stale_reason"]


def test_a_ledger_from_other_models_is_refused(client, day):
    con = sqlite3.connect(day / "ledger.sqlite")
    v = json.loads(con.execute("SELECT v FROM meta").fetchone()[0])
    con.execute("UPDATE meta SET v = ?", (json.dumps(v).replace(A.AR.ARRIVAL_RUN, "other"),))
    con.commit()
    assert client("08:45").get("/api/status").status_code == 503


# ---- one-change journeys and the pages


def ask_changes(client, clock_at, **q):
    return client(clock_at).get(
        "/api/changes", params={"from": "BRI", "to": "EUS", "at": "2026-10-08T08:30", **q}
    )


def test_a_change_pairs_the_trains_and_carries_the_same_chance_as_its_page(client, monkeypatch):
    monkeypatch.setattr(A, "minutes_needed", lambda *a: 12.0)
    (c,) = ask_changes(client, "09:05").json()["changes"]
    assert (c["inbound_rid"], c["outbound_rid"], c["hub"]["crs"]) == (IN, OUT, "BHM")
    assert c["start"]["planned"] == "2026-10-08T09:00:00+01:00"
    assert c["finish"]["planned"] == "2026-10-08T11:40:00+01:00"
    assert (c["planned_gap_min"], c["expected_gap_min"]) == (20, 16)
    page = (
        client("09:05")
        .get("/api/change", params={"inbound": IN, "outbound": OUT, "hub": "BHM"})
        .json()
    )
    assert c["chance_of_making_it"] == page["chance_of_making_it"] == 0.4


def test_a_change_too_tight_on_paper_or_onto_a_cancelled_train_is_not_offered(client, monkeypatch):
    monkeypatch.setattr(A, "minutes_needed", lambda *a: 21.0)
    assert (
        ask_changes(client, "07:30").json()["changes"][0]["outbound_rid"] == GONE
    )  # 09:30, not 09:20
    monkeypatch.setattr(A, "minutes_needed", lambda *a: 12.0)
    assert ask_changes(client, "09:10").json()["changes"] == []  # one deleted, one cancelled
    monkeypatch.setattr(A, "minutes_needed", lambda *a: None)
    assert ask_changes(client, "08:05").json()["changes"] == []  # no change time is ever assumed


def test_before_the_first_score_the_time_it_comes_is_given(client, monkeypatch):
    monkeypatch.setattr(A, "minutes_needed", lambda *a: 12.0)
    c = ask_changes(client, "08:10").json()["changes"][0]
    assert c["chance_of_making_it"] is None and c["first_score_at"] == "2026-10-08T09:20:00+01:00"


def test_changes_refuse_bad_searches(client):
    assert ask_changes(client, "08:05", **{"from": "ZZZ"}).status_code == 404
    assert ask_changes(client, "08:05", to="BRI").status_code == 422
    assert ask_changes(client, "08:05", at="2026-02-30T10:00").status_code == 422


def test_the_pages_are_served_and_load_nothing_from_outside(client):
    c = client("08:05")
    for f in ("/", "/app.js", "/app.css", "/icon.svg"):
        r = c.get(f)
        assert r.status_code == 200 and "default-src 'self'" in r.headers["content-security-policy"]
        assert not [
            u
            for u in ("http://", "https://")
            if u in r.text.replace("http://www.w3.org/2000/svg", "")
        ]
    js = c.get("/app.js").text
    assert "innerHTML" not in js and "insertAdjacentHTML" not in js and "eval(" not in js
    assert c.get("/api/nothing").status_code == 404
    assert c.get("/api/status").headers["cache-control"] == "no-store"

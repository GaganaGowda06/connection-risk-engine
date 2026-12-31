# ruff: noqa: E501
"""The passenger site's clock, board and API on a small made-up day."""

import json
import os
import re
import sqlite3
from datetime import date

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from fastapi.testclient import TestClient

from rail_risk.passenger import api as A
from rail_risk.passenger import board as B
from rail_risk.passenger import demo as D
from rail_risk.passenger import score as S
from rail_risk.passenger.clock import Clock, parse_utc
from rail_risk.serving import provenance as PV

DAY = date(2026, 10, 8)
IN, OUT, GONE = "202610080000001", "202610080000002", "202610080000003"
EARLY = "202610080000004"


def T(hhmm: str, sec: int = 0) -> pd.Timestamp:
    return pd.Timestamp(f"2026-10-08 {hhmm}:{sec:02d}", tz="UTC")


def E(hhmm: str) -> int:
    return int(T(hhmm).timestamp())


def write(root, table, rows, split="train_pool"):
    df = pd.DataFrame(rows).assign(split=split)
    for c in df.columns:
        if c in (
            "message_time",
            "pt_arr",
            "pt_dep",
            "est",
            "actual",
            "wt_arr",
            "wt_dep",
            "wt_pass",
        ):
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
            "suppressed": False, "actual_removed": False, "wt_arr": None, "wt_dep": None, "wt_pass": None,
            "loc_late_reason": None, "ts_late_reason": None, "length": None, "message_time": seen}  # fmt: skip
    return {**base, **k}


def make_day(root, split="train_pool"):
    write(root, "schedules", [
        sched(IN), sched(OUT), sched(EARLY), sched(GONE), sched(GONE, "08:00", deleted=True),
        sched("202610080000009", train_cat="BR"),
    ], split)  # fmt: skip
    write(root, "schedule_points", [
        point(IN, 0, "BRST", dep="08:00"), point(IN, 5, "NEWST", arr="09:00", dep="09:05"),
        point(IN, 9, "MANC", arr="10:30"),
        point(OUT, 0, "NEWST", dep="09:20"), point(OUT, 9, "EUSTON", arr="10:40"),
        point(OUT, 0, "NEWST", dep="09:20", seen="09:10", cancelled=True),
        point(OUT, 9, "EUSTON", arr="10:40", seen="09:10", cancelled=True),
        point(EARLY, 0, "BRST", dep="07:20"), point(EARLY, 9, "NEWST", arr="08:30"),
        point(GONE, 0, "NEWST", dep="09:30"), point(GONE, 9, "EUSTON", arr="10:50"),
        point("202610080000009", 0, "NEWST", dep="09:25"), point("202610080000009", 5, "EUSTON", arr="12:25"),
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


class FakeScorer:
    """Fixed answers, so these tests need no trained model."""

    hubs, min_lead, max_lead, max_gap, run_id = ("BHM", "MAN"), -10, 60, 60, "fake"

    def score(self, board, pairs, now):
        late = 0.2 if now < E("09:05") else 0.6
        return [
            {"p_miss": 0.01 if p["in_rid"] == EARLY else late, "stale": False, "arrived": False,
             "arrival": [now, now + 60, now + 120]}
            for p in pairs
        ]  # fmt: skip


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
    con.commit()
    con.close()
    monkeypatch.setattr(A, "BOARD", day / "board.sqlite")
    monkeypatch.setattr(A, "LEDGER", day / "ledger.sqlite")
    monkeypatch.setattr(A, "PLATFORMS", day / "no-platforms.sqlite")
    monkeypatch.setattr(A, "_local", type("L", (), {})())
    monkeypatch.setattr(A, "scorer", FakeScorer)
    monkeypatch.setattr(A, "_trains", {})
    A._asked.update(minute=0, by={})
    monkeypatch.setattr(A, "official_minutes", lambda *a: 12.0)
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

    # before the model speaks, the range comes from the live time and past days
    assert pred("08:44")["items"][0]["likely"].startswith("2026-10-08T11:4")
    assert pred("08:45")["items"][0]["likely"] == "2026-10-08T11:41:00+01:00"
    assert pred("09:05")["items"][0]["range80"] == [
        "2026-10-08T11:42:00+01:00",
        "2026-10-08T11:50:00+01:00",
    ]
    assert pred("09:10") == {"items": [], "why_none": "The train is cancelled."}


def test_a_route_without_a_model_gets_a_range_from_past_days(client, monkeypatch):
    monkeypatch.setattr(A, "modelled_routes", lambda: frozenset({("KGX", "LDS")}))
    p = client("08:05").get(f"/api/train/{IN}").json()["prediction"]
    assert [x["destination"] for x in p["items"]] == ["MAN"] and p["why_none"] is None
    lo, hi = p["items"][0]["range80"]
    assert lo <= p["items"][0]["likely"] <= hi


def test_the_change_answer_follows_the_clock(client, monkeypatch):
    monkeypatch.setattr(A, "official_minutes", lambda *a: 12.0)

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


def test_the_change_page_says_what_to_do_if_it_is_missed(client):
    q = {"inbound": IN, "outbound": OUT, "hub": "BHM", "to": "EUS", "from": "BRI"}
    r = client("07:10").get("/api/change", params=q).json()
    assert [n["rid"] for n in r["if_missed"]] == [GONE]
    assert r["if_missed"][0]["arrival"]["planned"] == "2026-10-08T11:50:00+01:00"
    r = client("08:21").get("/api/change", params=q).json()
    assert r["if_missed"] == [] and r["safer_start"] is None  # deleted; the early train has gone


def test_a_safer_start_is_only_offered_while_it_can_be_caught(client, monkeypatch):
    monkeypatch.setattr(FakeScorer, "max_lead", 240)
    q = {"inbound": IN, "outbound": OUT, "hub": "BHM", "from": "BRI"}
    s = client("07:10").get("/api/change", params=q).json()["safer_start"]
    assert s["inbound_rid"] == EARLY and s["chance_of_making_it"] == 0.99
    assert client("07:21").get("/api/change", params=q).json()["safer_start"] is None


def test_a_station_without_the_model_and_a_missing_model_are_said_plainly(
    client, monkeypatch, tmp_path
):
    q = {"inbound": IN, "outbound": OUT, "hub": "BRI"}
    assert "aren't covered" in client("08:20").get("/api/change", params=q).json()["detail"]
    monkeypatch.undo()
    monkeypatch.setattr(A, "MODEL_CARD", tmp_path / "none.json")
    with pytest.raises(A.HTTPException, match="not here"):
        A.scorer()


def test_a_new_model_card_is_served_without_a_restart(monkeypatch, tmp_path):
    card = tmp_path / "model.json"
    monkeypatch.setattr(A, "MODEL_CARD", card)
    monkeypatch.setattr(A, "MODELS", tmp_path)
    monkeypatch.setattr(A, "Scorer", lambda path, guard: path.stem)
    A._card_run.cache_clear()
    A._load_scorer.cache_clear()
    for k, run in enumerate(("one", "two", "one")):
        (tmp_path / f"{run}.joblib").touch()
        card.write_text(json.dumps({"run_id": run}))
        os.utime(card, ns=(k, k))
        assert A.scorer() == run
    A._card_run.cache_clear()
    A._load_scorer.cache_clear()


# ---- what a passenger must not be told


@pytest.fixture
def altered(monkeypatch):
    """Serve the board's trains with some stops changed: {(rid, station): {field: value}}."""
    real = A.known_train

    def set_to(changes):
        def known(rid, now):
            t = real(rid, now)
            if t is None:
                return None
            calls = [{**c, **changes.get((rid, c["crs"]), {})} for c in t["calls"]]
            return {**t, "calls": calls}

        monkeypatch.setattr(A, "known_train", known)

    return set_to


JOURNEY = {"inbound": IN, "outbound": OUT, "hub": "BHM", "from": "BRI", "to": "EUS"}


@pytest.mark.parametrize("where,word", [((IN, "BRI"), "Bristol"), ((OUT, "EUS"), "Euston")])
def test_no_chance_when_the_train_is_cancelled_at_the_passengers_own_end(
    client, altered, where, word
):
    c = client("08:21")
    assert c.get("/api/change", params=JOURNEY).json()["chance_of_making_it"] == 0.8
    altered({where: {"cancelled": 1}})
    r = c.get("/api/change", params=JOURNEY).json()
    assert r["chance_of_making_it"] is None and r["off"] and word in r["why_none"]


def test_a_second_train_with_no_departure_report_stops_showing_a_chance(client, altered):
    keep = {"cancelled": 0}
    altered({(OUT, "BHM"): keep, (OUT, "EUS"): keep})
    ask = lambda at: client(at).get("/api/change", params=JOURNEY).json()  # noqa: E731
    assert ask("09:24")["chance_of_making_it"] is not None
    r = ask("09:26")
    assert r["chance_of_making_it"] is None and "no report has come in" in r["why_none"]
    altered({(OUT, "BHM"): {**keep, "dep_est": E("09:50")}, (OUT, "EUS"): keep})
    r = ask("09:31")
    assert r["chance_of_making_it"] is None and "too late for the model" in r["why_none"]


def test_a_late_train_is_still_found_until_it_leaves(client, day):
    def find(at):
        q = {"from": "BRI", "to": "BHM"}
        return [t["rid"] for t in client(at).get("/api/trains", params=q).json()["trains"]]

    assert find("08:00") == [IN]
    assert find("08:02") == []  # overdue with no report at all: it may have gone
    assert find("08:04") == []  # reported gone at 08:03
    con = sqlite3.connect(day / "board.sqlite")
    con.execute(
        "UPDATE events SET actual = NULL, est = ? WHERE rid = ? AND event = 'dep'", (E("08:12"), IN)
    )
    con.commit()
    con.close()
    assert find("08:10") == [IN]
    assert find("08:13") == []


def test_a_direct_train_cut_short_can_still_start_a_journey(client, altered, monkeypatch):
    """The first train also ran to Euston, until that part was cancelled."""
    real = A.known_train

    def known(rid, now):
        t = real(rid, now)
        if rid == IN:
            t["calls"][-1] = {**t["calls"][-1], "crs": "EUS", "cancelled": gone}
        return t

    monkeypatch.setattr(A, "known_train", known)
    gone = 0
    assert ask_changes(client, "07:30").json()["changes"] == []
    gone = 1
    A._trains = {}
    found = ask_changes(client, "07:30").json()["changes"]
    assert [c["inbound_rid"] for c in found] == [IN]


def test_an_arrival_is_never_forecast_in_the_past(client, monkeypatch):
    answer = {"p_miss": 0.1, "stale": False, "arrived": False}
    now = E("08:21")
    for given, want in (((-300, -60, 120), [0, 0, 120]), ((-300, -200, -100), None)):
        monkeypatch.setattr(
            FakeScorer, "score",
            lambda self, b, pairs, t, g=given: [{**answer, "arrival": [now + x for x in g]}] * len(pairs),
        )  # fmt: skip
        got = client("08:21").get("/api/change", params=JOURNEY).json()["arrival_range"]
        at = now - now % 10
        assert got == (want and [A.iso(max(at, now + x)) for x in given])


def test_trains_that_join_are_not_called_a_change(tmp_path):
    make_day(tmp_path)
    row = {
        "main_rid": OUT,
        "assoc_rid": IN,
        "category": "JJ",
        "tiploc": "NEWST",
        "is_deleted": False,
    }
    write(tmp_path, "associations", [
        {**row, "is_cancelled": False, "message_time": T("02:00")},
        {**row, "is_cancelled": True, "message_time": T("08:30")},
    ])  # fmt: skip
    B.build(tmp_path, [DAY], tmp_path / "b.sqlite", tmp_path / "st.parquet", 1)
    b = B.Board(tmp_path / "b.sqlite")
    seen = [b.joined(IN, OUT, "NEWST", E(t)) for t in ("01:00", "03:00", "08:31")]
    assert seen == [False, True, False]
    assert not b.joined(IN, GONE, "NEWST", E("03:00"))


def test_a_time_with_no_timetable_is_refused_rather_than_empty(client):
    r = client("08:05").get("/api/trains", params={"from": "BRI", "at": "2026-10-20T08:00"})
    assert r.status_code == 422 and "No timetable" in r.json()["detail"]


def test_one_address_cannot_ask_without_end(client, monkeypatch):
    monkeypatch.setattr(A, "PER_MINUTE", 3)
    monkeypatch.setattr(A.time, "time", lambda: 600.0)
    A._asked.update(minute=0, by={})
    c = client("08:05")
    codes = [c.get("/api/stations", params={"q": "bri"}).status_code for _ in range(5)]
    assert codes == [200, 200, 200, 429, 429]
    assert c.get("/").status_code == 200  # the pages themselves still load
    monkeypatch.setattr(A.time, "time", lambda: 660.0)
    assert c.get("/api/stations", params={"q": "bri"}).status_code == 200


def test_only_the_newest_moments_are_kept_in_memory(client):
    for at in ("08:05", "08:06", "08:07", "08:08", "08:09"):
        client(at).get(f"/api/train/{IN}")
        assert E(at) in A._trains and len(A._trains) <= 3
    assert E("08:05") not in A._trains


def test_the_demo_day_works_without_any_real_data(tmp_path):
    D.write_day(tmp_path)
    n = B.build(tmp_path, [D.DAY], tmp_path / "b.sqlite", tmp_path / "stations.parquet", 1)
    assert n["trains"] > 400 and n["cancels"] > 0
    b = B.Board(tmp_path / "b.sqlite")
    rid = b.candidates("AST", "dep", E("08:00"), E("09:00"), E("07:55"), dest="BHM")[0]
    assert b.train(rid, E("07:55"))["calls"][0]["name"] == "Aston"


# ---- the change model's inputs


def test_the_model_sees_only_what_was_known_at_that_minute(day):
    b = B.Board(day / "board.sqlite")
    pair = [{"in_rid": IN, "out_rid": OUT, "hub": "BHM", "tpl": "NEWST", "mct_min": 12.0}]

    def at(now):
        return S.rows(b, pair, now).iloc[0]

    r = at(E("08:03"))
    assert r["gap"] == 20 and r["slack_min"] == 8 and r["horizon_min"] == 77
    assert pd.isna(r["in_last_late_s"]) and pd.isna(r["in_fc_late_s"])
    r = at(E("08:45"))
    assert (r["in_last_late_s"], r["in_last_age_s"], r["in_fc_late_s"]) == (180, 42 * 60, 240)
    assert pd.isna(r["in_arr_late_s"]) and r["cong_recent_n"] == 0
    r = at(E("09:09"))
    assert r["in_arr_late_s"] == 360 and r["cong_recent_n"] == 1 and not r["out_cancel_known"]
    r = at(E("09:10"))
    assert r["out_cancel_known"] and r["cong_cancel_n"] == 1


def test_trains_that_never_met_on_paper_get_no_row(day):
    b = B.Board(day / "board.sqlite")
    pair = {"hub": "MAN", "tpl": "MANC", "mct_min": 10.0, "in_rid": IN, "out_rid": OUT}
    assert S.rows(b, [pair], E("08:45")).empty
    assert S.rows(b, [{**pair, "tpl": "NEWST"}], E("01:00")).empty  # before the timetable


def test_the_longest_silence_counts_the_one_still_running(day):
    b = B.Board(day / "board.sqlite")
    s = b.silence(E("08:59"), (15, 60))
    assert s["age"] == 18 and s[15] == 18 and s[60] == 18


def test_the_real_scorer_answers_in_the_shape_the_site_uses(day, monkeypatch):
    """FakeScorer stands in for it above, so the two must agree."""
    sc = object.__new__(S.Scorer)
    sc.hubs, sc.min_lead, sc.max_lead, sc.max_gap, sc.run_id = ("BHM",), -10, 60, 60, "x"
    sc.bar, sc.guard = {("*", -1): 0.5}, S.Guard(design="widen")
    monkeypatch.setattr(
        sc, "predict", lambda d: d.assign(p_model=0.3, arr_lo=1, arr_mid=2, arr_hi=9)
    )
    b = B.Board(day / "board.sqlite")
    good = {"in_rid": IN, "out_rid": OUT, "hub": "BHM", "tpl": "NEWST", "mct_min": 12.0}
    none, got = sc.score(b, [{**good, "in_rid": "x"}, good], E("08:45"))
    assert none is None and got.keys() == FakeScorer().score(b, [good], E("08:45"))[0].keys()
    assert got["p_miss"] == 0.3 and got["arrival"][0] == E("09:01")
    assert sc.score(b, [good], E("08:19")) == [None]  # more than max_lead before


def test_values_between_fitted_lead_times_are_read_in_a_straight_line():
    v = S._Between({10: 1.0, 20: 3.0})
    assert [v.get(x) for x in (0, 10, 15, 20, 99)] == [1.0, 1.0, 2.0, 3.0, 3.0]


def test_two_versions_in_one_second_do_not_repeat_or_hide_a_stop(tmp_path):
    make_day(tmp_path)
    d = tmp_path / "schedule_points" / f"service_date={DAY}" / "x.parquet"
    df = pq.read_table(d).to_pandas()
    more = df[(df.rid == IN)].assign(message_time=T("08:00") + pd.Timedelta("0.2s"))
    last = more.assign(message_time=T("08:00") + pd.Timedelta("0.7s"), cancelled=True)
    pq.write_table(pa.Table.from_pandas(pd.concat([df, more, last]), preserve_index=False), d)
    B.build(tmp_path, [DAY], tmp_path / "b.sqlite", tmp_path / "st.parquet", 1)
    calls = B.Board(tmp_path / "b.sqlite").train(IN, E("08:05"))["calls"]
    assert len(calls) == 3 and all(c["cancelled"] for c in calls)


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
        # the only outside addresses are links somebody can press: credits, licences and the ICO
        assert set(re.findall(r"https?://[\w.-]+", r.text)) <= {
            "http://www.w3.org",
            "https://www.nationalrail.co.uk",
            "https://github.com",
            "https://opendatacommons.org",
            "https://www.nationalarchives.gov.uk",
            "https://ilovetrains.co.uk",
            "https://ico.org.uk",
        }
    js = c.get("/app.js").text
    assert "innerHTML" not in js and "insertAdjacentHTML" not in js and "eval(" not in js
    assert c.get("/api/nothing").status_code == 404
    assert c.get("/api/status").headers["cache-control"] == "no-store"

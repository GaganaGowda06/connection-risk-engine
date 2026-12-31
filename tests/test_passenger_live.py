# ruff: noqa: E501, F811
"""The live board, the feed that fills it, and alerts to a closed phone."""

import gzip
import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
from datetime import date

import httpx
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

from rail_risk.ingest import darwin_pport as D
from rail_risk.passenger import api as A
from rail_risk.passenger import feed as F
from rail_risk.passenger import history as R
from rail_risk.passenger import pages as G
from rail_risk.passenger import past as H
from rail_risk.passenger import push as N
from rail_risk.passenger import records as K
from rail_risk.passenger import run as RUN
from rail_risk.passenger import watch as W
from rail_risk.passenger.board import Board
from rail_risk.passenger.live import LiveBoard, from_json, from_xml
from test_passenger import DAY, IN, OUT, E, client, day  # noqa: F401

RID = "202610088000001"


def msg(ts, **ur):
    return {
        "ts": f"2026-10-08T{ts}+01:00",
        "version": "18.0",
        "uR": {"updateOrigin": "Darwin", **ur},
    }


def timetable(**more):
    return {"rid": RID, "uid": "X1", "trainId": "1A01", "ssd": "2026-10-08", "toc": "VT",
            "OR": {"tpl": "BHAMNWS", "act": "TB", "ptd": "10:20", "wtd": "10:20"},
            "IP": {"tpl": "COVNTRY", "act": "T ", "pta": "10:40", "ptd": "10:41", "wta": "10:40", "wtd": "10:41"},
            "PP": [{"tpl": "RUGBY", "wtp": "10:55"}],
            "DT": {"tpl": "EUSTON", "act": "TF", "pta": "11:40", "wta": "11:40"}, **more}  # fmt: skip


def location(**ev):
    return {"rid": RID, "ssd": "2026-10-08", "LateReason": "832",
            "Location": {"tpl": "COVNTRY", "wta": "10:40", "wtd": "10:41", "pta": "10:40", "ptd": "10:41",
                         "length": "9", "plat": {"platsrc": "A", "": "3"}, **ev}}  # fmt: skip


@pytest.fixture
def ref(tmp_path):
    import duckdb

    f = tmp_path / "ref.parquet"
    rows = "('BHAMNWS','BHM','Birmingham New Street'),('COVNTRY','COV','Coventry'),('EUSTON','EUS','London Euston')"
    con = duckdb.connect()
    con.execute("CREATE TABLE t (tiploc TEXT, crs TEXT, station_name TEXT)")
    con.execute(f"INSERT INTO t VALUES {rows}")  # noqa: S608
    con.execute("ALTER TABLE t ADD COLUMN naptan_name TEXT")
    con.table("t").write_parquet(str(f))
    return f


@pytest.fixture
def live(tmp_path, ref):
    b = LiveBoard(tmp_path / "live.sqlite", ref)
    yield b
    b.con.close()


def test_the_feeds_json_gives_the_same_train_as_the_archives_xml():
    xml = b"""<?xml version="1.0"?><Pport xmlns="http://www.thalesgroup.com/rtti/PushPort/v18" xmlns:s="urn:s" ts="2026-10-08T03:00:00+01:00">
    <uR updateOrigin="Darwin"><schedule rid="202610088000001" uid="X1" trainId="1A01" ssd="2026-10-08" toc="VT">
    <s:OR tpl="BHAMNWS" act="TB" ptd="10:20" wtd="10:20"/><s:IP tpl="COVNTRY" act="T " pta="10:40" ptd="10:41" wta="10:40" wtd="10:41"/>
    <s:PP tpl="RUGBY" wtp="10:55"/><s:DT tpl="EUSTON" act="TF" pta="11:40" wta="11:40"/></schedule></uR></Pport>""".replace(b"\n    ", b"")  # fmt: skip

    def shape(el):
        return D.local_name(el.tag), dict(el.attrib), el.text, [shape(c) for c in el]

    assert shape(from_xml(xml)[0][0]) == shape(
        from_json(msg("03:00:00", schedule=timetable()))[0][0]
    )


def test_stops_keep_their_order_over_midnight_and_when_a_train_starts_part_way():
    s = timetable(OR={"tpl": "B", "ptd": "23:50", "wtd": "23:50"}, PP=[], DT={"tpl": "E", "wta": "00:20"},
                  IP=[{"tpl": "D", "wta": "00:10"}, {"tpl": "A", "wta": "23:40", "can": "true"}, {"tpl": "C", "wta": "00:01"}])  # fmt: skip
    got = [c.get("tpl") for c in from_json({"uR": {"schedule": s}})[0][0]]
    assert got == ["A", "B", "C", "D", "E"]


def test_a_train_is_followed_from_timetable_to_cancellation(live, tmp_path):
    live.take(from_json(msg("03:00:00", schedule=timetable())))
    live.take(from_json(msg("10:30:00", TS=location(arr={"et": "10:47"}, dep={"et": "10:48"}))))
    live.take(from_json(msg("10:46:30", TS=location(arr={"at": "10:46"}))))
    live.take(from_json(msg("10:50:00", schedule=timetable(cancelReason="525", DT={"tpl": "EUSTON", "act": "TF", "pta": "11:40", "wta": "11:40", "can": "true"}))))  # fmt: skip
    live.commit()
    b = Board(tmp_path / "live.sqlite")
    assert b.train(RID, E("01:59")) is None
    t = b.train(RID, E("09:31"))
    cov = t["calls"][1]
    assert [c["crs"] for c in t["calls"]] == ["BHM", "COV", "EUS"]
    assert (cov["arr_est"], cov["arr_actual"], cov["arr_plat"], cov["coaches"]) == (
        E("09:47"),
        None,
        "3",
        9,
    )
    assert t["late_reason"] == 832
    t = b.train(RID, E("09:47"))
    assert t["calls"][1]["arr_actual"] == E("09:46") and not t["calls"][2]["cancelled"]
    t = b.train(RID, E("09:50"))
    assert t["calls"][2]["cancelled"] and t["cancel_reason"] == 525
    assert b.station_name("COV") == "Coventry"


def test_a_message_is_never_counted_twice_even_after_a_restart(tmp_path, ref):
    path = tmp_path / "b.sqlite"
    say = [msg("03:00:00", schedule=timetable()), msg("10:46:30", TS=location(arr={"at": "10:46"}))]

    def rows():
        con = sqlite3.connect(path)
        return {t: con.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in ("trains", "events", "reports", "arrivals", "whys", "coaches")}  # noqa: S608  # fmt: skip

    b = LiveBoard(path, ref)
    for i, m in enumerate(say):
        assert b.take(from_json(m), 0, 100 + i)
    b.close()
    was = rows()
    b = LiveBoard(path, ref)
    assert b.next_offset() == 102
    assert not any(b.take(from_json(m), 0, 100 + i) for i, m in enumerate(say))
    # the same news under a new number adds a timetable version and a report, and no change
    b.take(from_json(say[1]), 0, 102)
    b.close()
    assert rows() == {**was, "reports": was["reports"] + 1}


def test_a_crash_loses_the_rows_and_the_place_together(tmp_path, ref):
    b = LiveBoard(tmp_path / "b.sqlite", ref)
    b.take(from_json(msg("03:00:00", schedule=timetable())), 0, 7)
    b.commit()
    b.take(from_json(msg("10:46:30", TS=location(arr={"at": "10:46"}))), 0, 8)
    b.con.close()  # as a kill would: nothing since the last commit is kept
    b = LiveBoard(tmp_path / "b.sqlite", ref)
    assert b.next_offset() == 8
    assert b.con.execute("SELECT count(*) FROM events").fetchone()[0] == 0
    b.close()


@pytest.mark.parametrize("bad", [{}, {"ts": "nonsense", "uR": {}}, {"ts": None}, {"FailureResp": "x"},
                                 msg("03:00:00", schedule={"rid": "x"}), msg("03:00:00", TS={"rid": RID, "Location": {"wta": "99:xx", "arr": {"et": "x"}}})])  # fmt: skip
def test_a_broken_message_is_passed_over(live, bad):
    live.take(from_json(bad), 0, 5)
    assert live.next_offset() == 6
    assert live.take(from_json(msg("03:00:00", schedule=timetable())), 0, 6)


def test_freight_and_buses_are_left_out_until_a_train_turns_out_to_carry_people(live):
    live.take(from_json(msg("03:00:00", schedule=timetable(trainCat="BR"))))
    live.take(from_json(msg("03:00:01", schedule=timetable(isActive="false"))))
    assert live.con.execute("SELECT count(*) FROM trains").fetchone()[0] == 0
    live.take(from_json(msg("03:05:00", schedule=timetable())))
    assert live.con.execute("SELECT count(*) FROM trains").fetchone()[0] == 3


def test_old_days_are_removed_and_today_stays(live):
    live.take(from_json(msg("03:00:00", schedule=timetable())))
    assert live.forget(date(2026, 10, 9)) == 0
    assert live.forget(date(2026, 10, 12)) > 0
    for t in ("trains", "calls", "visits", "firsts", "once"):
        assert live.con.execute(f"SELECT count(*) FROM {t}").fetchone()[0] == 0  # noqa: S608


def test_a_recorded_board_is_never_written_to(day, ref):
    with pytest.raises(ValueError, match="recorded"):
        LiveBoard(day / "board.sqlite", ref)


def test_a_late_start_says_that_trains_are_missing(live, tmp_path, monkeypatch):
    live.take(from_json(msg("10:46:30", schedule=timetable())))
    live.commit()
    monkeypatch.setattr(A, "BOARD", tmp_path / "live.sqlite")
    monkeypatch.setattr(A, "_local", type("L", (), {})())
    assert A.partial(E("12:00"))
    # nights that come in without a silence
    quiet = [E("00:00") // 60 + n + m for n in (0, 1440) for m in range(0, 200, 5)]
    live.con.executemany("INSERT OR IGNORE INTO minutes VALUES (?)", [(m,) for m in quiet])
    live.commit()
    assert not A.partial(E("12:00") + 86400)
    live.con.execute("UPDATE meta SET v = ? WHERE k = 'since'", (str(E("00:30") - 3600),))
    live.commit()
    assert not A.partial(E("12:00"))  # half past midnight in the UK, before the timetable comes


# ---- the feed


def _capture(root, hour, lines):
    d = root / hour[:10]
    d.mkdir(parents=True, exist_ok=True)
    with gzip.open(d / f"{hour[11:]}.jsonl.gz", "wt") as f:
        for i, (t, p) in enumerate(lines):
            f.write(
                json.dumps({"partition": 0, "offset": i, "kafka_ts": t * 1000, "payload": p}) + "\n"
            )


def test_recorded_play_leaves_out_trains_of_a_closed_day(tmp_path):
    shut = {**timetable(), "rid": "202610178000001", "ssd": "2026-10-17"}
    link = {
        "tiploc": "X",
        "category": "NP",
        "main": {"rid": "202610178000001"},
        "assoc": {"rid": RID},
    }
    _capture(
        tmp_path,
        "2026-10-16T09",
        [(E("09:00") + 8 * 86400, msg("10:00:00", schedule=[shut, timetable()], association=link))],
    )
    t = E("09:00") + 8 * 86400
    ((_, _, p),) = F.recorded(t, t + 60, tmp_path)
    assert [x["rid"] for x in p["uR"]["schedule"]] == [RID] and p["uR"]["association"] == []


@pytest.mark.parametrize("day_no", [9, 78])  # 17 October is locked, 25 December is kept
def test_recorded_play_refuses_a_closed_day(tmp_path, day_no):
    t = E("09:00") + day_no * 86400
    with pytest.raises(PermissionError):
        list(F.recorded(t, t + 60, tmp_path))


@pytest.mark.parametrize("module", [F, RUN])
def test_nothing_connects_to_the_live_feed_by_accident(module, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["x", "live"] if module is F else ["x", "--live"])
    with pytest.raises(SystemExit):
        module.main()
    assert "--go-live" in capsys.readouterr().err


def test_a_part_that_stops_is_started_again_and_a_refused_one_only_later(tmp_path):
    f = tmp_path / "n"
    again = f"open({str(f)!r}, 'a').write('x')"
    stop, _ = RUN.keep_running({"a": [sys.executable, "-c", again], "b": [sys.executable, "-c", again.replace("'x'", "'y'") + "; raise SystemExit(2)"]}, threading.Event(), 0.05, 60)  # fmt: skip
    for _ in range(100):
        if f.exists() and f.read_text().count("x") >= 2 and "y" in f.read_text():
            break
        time.sleep(0.05)
    stop()
    assert f.read_text().count("x") >= 2 and f.read_text().count("y") == 1


def test_stopping_the_live_site_stops_the_feed_too(tmp_path):
    """A feed left behind would keep the board locked against the next start."""
    pid, code = tmp_path / "pid", tmp_path / "run.py"
    part = f"import os, time; open({str(pid)!r}, 'w').write(str(os.getpid())); time.sleep(60)"
    code.write_text(
        "import argparse, sys\n"
        "from rail_risk.passenger import run as R\n"
        "real = R.keep_running\n"
        f"R.keep_running = lambda parts, done: real({{'feed': [sys.executable, '-c', {part!r}]}}, done)\n"
        "R.serve_live(argparse.Namespace(host='127.0.0.1', port=0, workers=1))\n"
    )
    env = {**os.environ, "RAIL_BOARD": str(tmp_path / "none.sqlite"), "RAIL_SITE": ""}
    p = subprocess.Popen([sys.executable, str(code)], env=env, stderr=subprocess.PIPE, text=True)
    try:
        for line in p.stderr:
            if "running on" in line:
                break
        for _ in range(200):
            if pid.exists() and pid.read_text():
                break
            time.sleep(0.05)
        p.terminate()
        p.wait(20)
        with pytest.raises(ProcessLookupError):
            os.kill(int(pid.read_text()), 0)
    finally:
        p.kill()


def test_every_station_can_be_searched_before_a_train_has_called(live, tmp_path):
    live.commit()
    assert Board(tmp_path / "live.sqlite").station_name("COV") == "Coventry"


def _a_day(live, monkeypatch, quiet=()):
    """The timetable, an arrival four minutes late, and a message every five minutes until morning."""
    monkeypatch.setattr(K, "kept", lambda d: False)
    live.take(from_json(msg("00:30:00", schedule=timetable())))
    live.take(from_json(msg("10:45:00", TS=location(arr={"at": "10:44"}))))
    a = K._uk(DAY, 1) // 60
    live.con.executemany("INSERT OR IGNORE INTO minutes VALUES (?)", [(m,) for m in range(a, a + 28 * 60, 5) if not any(x <= m - a < y for x, y in quiet)])  # fmt: skip
    live.commit()


def test_a_finished_day_is_added_to_the_records(live, tmp_path, monkeypatch):
    _a_day(live, monkeypatch)
    monkeypatch.setattr(R, "MIN_DAYS", 1)
    got = K.add(tmp_path / "live.sqlite", DAY, tmp_path / "records", tmp_path / "h.sqlite")
    assert got["days"] == 1 and got["stops"] == 1  # nobody reported Euston
    past = R.History(tmp_path / "h.sqlite").past("COV", "10:40", "VT", "1A01", "2026-10-09")
    assert past == [("2026-10-08", 4, 832)]
    rows = K.board_runs(tmp_path / "live.sqlite", DAY, ["COVNTRY"])
    assert [(r[1], r[2], r[8]) for r in rows] == [("arr", "10:40", 0), ("dep", "10:41", 0)]
    assert rows[0][7] - rows[0][6] == 240


def test_a_day_with_a_silence_is_never_added_to_the_records(live, tmp_path, monkeypatch):
    _a_day(live, monkeypatch, quiet=[(600, 640)])
    with pytest.raises(K.NotWhole, match="nothing was heard for 4"):
        K.add(tmp_path / "live.sqlite", DAY, tmp_path / "records", tmp_path / "h.sqlite")
    assert not list((tmp_path / "records").glob("*.parquet"))


def test_days_kept_for_the_final_test_never_reach_the_records(tmp_path):
    assert K.kept(date(2026, 12, 22)) and K.kept(date(2027, 1, 4)) and not K.kept(date(2026, 12, 21))  # fmt: skip
    with pytest.raises(PermissionError):
        K.add(tmp_path / "none.sqlite", date(2026, 12, 28), tmp_path / "records")


def test_the_site_takes_up_a_new_records_file_without_a_restart(tmp_path, monkeypatch):
    from types import SimpleNamespace

    def make(n):
        c = sqlite3.connect(tmp_path / "new")
        c.execute("CREATE TABLE days (i INTEGER PRIMARY KEY, day TEXT)")
        c.executemany("INSERT INTO days VALUES (?, ?)", [(i, f"2026-10-0{i + 1}") for i in range(n)])  # fmt: skip
        c.commit()
        c.close()
        os.replace(tmp_path / "new", tmp_path / "h.sqlite")

    monkeypatch.setattr(G, "HISTORY", tmp_path / "h.sqlite")
    site = SimpleNamespace(_local=threading.local())
    assert G.history(site) is None
    make(2)
    first = G.history(site)
    assert len(first.days) == 2 and G.history(site) is first
    make(3)
    assert len(G.history(site).days) == 3


def test_a_new_day_of_changes_takes_the_oldest_ones_place(tmp_path):
    row = lambda d: ("X", "arr", "09:00", "VT", "1A01", d, 1, 1, 0)  # noqa: E731
    f = tmp_path / "past.sqlite"
    H.write_runs([row("2026-10-01"), row("2026-10-02")], f)
    for _ in range(2):  # adding a day twice leaves it there once
        assert H.add_runs([row("2026-10-03")], f, 2) == 2
    got = sqlite3.connect(f).execute("SELECT day FROM runs ORDER BY day").fetchall()
    assert got == [("2026-10-02",), ("2026-10-03",)]


def test_the_watch_tells_a_lasting_fault_once_and_its_end_once():
    w, bad = W.Watch(), {"stale": "It has stopped."}
    assert w.look(bad) == []  # it can be a restart
    assert w.look(bad) == ["It has stopped."]
    assert w.look(bad) == []
    assert w.look({}) == ["Over: It has stopped."]
    assert w.look({}) == []


@pytest.mark.parametrize(
    ("status", "said"),
    [({"stale": True, "stale_reason": "no train data for 9 minutes", "partial": False}, {"stale"}),
     ({"stale": False, "partial": True}, {"partial"}), ({}, {"down"}),
     ({"stale": False, "partial": False}, set())],
)  # fmt: skip
def test_the_watch_sees_what_is_wrong(status, said, monkeypatch):
    monkeypatch.setattr(W, "MIN_FREE_GB", 0)
    get = lambda url, timeout: httpx.Response(200, json=status, request=httpx.Request("GET", url))  # noqa: E731
    assert set(W.faults("http://x", get)) == said


# ---- alerts


def test_a_message_is_sealed_as_the_standard_says():
    # the worked example of RFC 8291, appendix A
    mine = ec.derive_private_key(
        int.from_bytes(N.unb64("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"), "big"),
        ec.SECP256R1(),
    )
    got = N.seal(b"When I grow up, I want to be a watermelon",
                 N.unb64("BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4"),
                 N.unb64("BTBZMqHH6r4Tts7J_aSIgg"), mine, N.unb64("DGv6ra1nlYgDCS1FRnbzlw"))  # fmt: skip
    assert N.b64(got) == (
        "DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_"
        "yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN"
    )


def test_the_signature_names_the_push_service_and_checks_out(tmp_path, monkeypatch):
    monkeypatch.setattr(N, "SITE", "https://trains.example")
    key = N.site_key(tmp_path / "k.pem")
    assert (tmp_path / "k.pem").stat().st_mode & 0o777 == 0o600
    token = N.signed("https://web.push.apple.com/abc", key, 1000).split("t=")[1].split(",")[0]
    head, claims, sig = token.split(".")
    assert json.loads(N.unb64(claims)) == {"aud": "https://web.push.apple.com", "exp": 44200, "sub": "https://trains.example"}  # fmt: skip
    raw = N.unb64(sig)
    der = encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
    key.public_key().verify(der, f"{head}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))


@pytest.mark.parametrize("url", ["http://fcm.googleapis.com/x", "https://localhost/x", "https://169.254.169.254/x",
    "https://fcm.googleapis.com.evil.example/x", "https://evil.example/fcm.googleapis.com", "https://fcm.googleapis.com:8443/x",
    "https://a@fcm.googleapis.com/x", "https://evilpush.apple.com/x", "https://[::1", "file:///etc/passwd", ""])  # fmt: skip
def test_we_only_ever_call_a_browsers_push_service(url):
    assert not N.allowed(url)


@pytest.fixture
def phone(client, tmp_path, monkeypatch):
    monkeypatch.setattr(N, "SITE", "https://trains.example")
    monkeypatch.setattr(N, "KEY", tmp_path / "key.pem")
    monkeypatch.setattr(N, "STORE", tmp_path / "alerts.sqlite")
    p = {"endpoint": "https://fcm.googleapis.com/fcm/send/abc", "keys": {
        "p256dh": N.b64(N.point(ec.generate_private_key(ec.SECP256R1()).public_key())), "auth": N.b64(b"0" * 16)}}  # fmt: skip
    return lambda **kw: {"phone": p, "mine": OUT, "from": "BHM", "to": "EUS", **kw}


def test_a_closed_phone_hears_of_a_cancellation_once_and_is_then_forgotten(client, phone):
    c = client("09:05")
    ident = c.post("/api/alerts", json=phone()).json()["id"]
    assert c.get(f"/api/alerts/{ident}").json() == {"on": True}
    con, sent = N.store(), []

    def send(r, said):
        sent.append(said)
        return "sent"

    assert N.sweep(A, send, con)["sent"] == 0  # nothing has happened yet
    client("09:12")
    page = c.get(f"/api/watch?mine={OUT}&from=BHM&to=EUS").json()["alert"]
    assert N.sweep(A, send, con)["sent"] == 1 and N.sweep(A, send, con)["sent"] == 0
    assert {k: sent[0][k] for k in ("title", "body")} == page["words"]
    assert sent[0]["url"] == f"/#/follow?mine={OUT}&from=BHM&to=EUS"
    assert c.delete(f"/api/alerts/{ident}").json() == {"removed": 1}
    assert con.execute("SELECT count(*) FROM follows").fetchone()[0] == 0


def test_an_alert_that_did_not_get_through_is_tried_again_and_then_given_up(client, phone):
    client("09:12").post("/api/alerts", json=phone())
    con = N.store()
    for _ in range(N.TRIES - 1):
        assert N.sweep(A, lambda *a: "later", con)["failed"] == 1
    assert con.execute("SELECT tries FROM follows").fetchone()[0] == N.TRIES - 1
    N.sweep(A, lambda *a: "later", con)
    assert con.execute("SELECT count(*) FROM follows").fetchone()[0] == 0


def test_followers_are_dropped_when_the_phone_or_the_time_is_gone(client, phone):
    c = client("09:12")
    c.post("/api/alerts", json=phone())
    con = N.store()
    N.sweep(A, lambda *a: "gone", con)
    assert con.execute("SELECT count(*) FROM follows").fetchone()[0] == 0
    c.post("/api/alerts", json=phone())
    N.sweep(A, lambda *a: "later", con, wall=lambda: time.time() + N.KEEP_S + 1)
    assert con.execute("SELECT count(*) FROM follows").fetchone()[0] == 0


def test_trouble_on_our_side_drops_nobody(client, phone, monkeypatch):
    client("09:12").post("/api/alerts", json=phone())
    monkeypatch.setattr(A, "watch", lambda *a: 1 / 0)
    con = N.store()
    assert N.sweep(A, None, con) == {"looked": 1, "sent": 0, "ended": 0, "failed": 0}
    assert con.execute("SELECT count(*) FROM follows").fetchone()[0] == 1


def test_bad_requests_for_alerts_are_refused(client, phone, monkeypatch):
    c = client("09:05")
    ask = phone()
    for bad, code in (({"phone": {**ask["phone"], "endpoint": "https://evil.example/x"}}, 422),
                      ({"phone": {**ask["phone"], "keys": {"p256dh": "A" * 87, "auth": "A" * 22}}}, 422),
                      ({"mine": "202610089999999"}, 404), ({"to": "ZZZ"}, 404), ({"mine": "x"}, 422)):  # fmt: skip
        assert c.post("/api/alerts", json={**ask, **bad}).status_code == code, bad
    # a form on another site can't ask for them
    assert (
        c.post(
            "/api/alerts", content=json.dumps(ask), headers={"content-type": "text/plain"}
        ).status_code
        == 422
    )
    for _ in range(N.MOST_PER_PHONE):
        assert c.post("/api/alerts", json=ask).status_code == 200
    assert c.post("/api/alerts", json=ask).status_code == 429
    monkeypatch.setattr(N, "SITE", "")
    assert c.get("/api/alerts/key").json() == {"key": None}
    assert c.post("/api/alerts", json=ask).status_code == 503


def test_the_sender_follows_no_redirect_and_reads_the_answer(client, phone):
    ask, seen = phone(), []

    def answer(request):
        seen.append(request)
        return httpx.Response(seen_codes.pop(0), headers={"location": "https://evil.example/"})

    seen_codes = [201, 410, 503, 302]
    send = N.Sender(httpx.Client(transport=httpx.MockTransport(answer), follow_redirects=False))
    row = {"endpoint": ask["phone"]["endpoint"], **ask["phone"]["keys"]}
    assert [send(row, {"title": "t"}) for _ in range(4)] == ["sent", "gone", "later", "later"]
    assert len(seen) == 4 and seen[0].headers["authorization"].startswith("vapid t=")
    assert b"title" not in seen[0].content

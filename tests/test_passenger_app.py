# ruff: noqa: E501, F811
"""The app's own pages: records from past days, reasons, boards, the last way home, the network."""

import json
import re
from datetime import timedelta
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from rail_risk.passenger import api as A
from rail_risk.passenger import history as R
from rail_risk.passenger import pages as G
from test_passenger import DAY, IN, OUT, E, client, day, make_day  # noqa: F401

STATIC = Path(A.STATIC)
CREW, UNNAMED = 525, 911


def test_the_reasons_are_the_published_ones_and_an_unknown_code_is_never_named():
    assert R.words(832) == "a fault with the signalling system"
    assert R.words(CREW) == "a shortage of train crew" and R.is_crew(CREW)
    assert R.words(UNNAMED) is None and R.words(None) is None and not R.is_crew(832)
    assert all(R.words(c) for c in R.reasons()["crew"])


def test_only_earlier_days_of_the_same_kind_count():
    days = [DAY - timedelta(days=k) for k in range(20, -3, -1)]  # two of them after the day asked
    h = R.History.__new__(R.History)
    h.days, h.kinds = [str(d) for d in days], [R.day_kind(str(d)) for d in days]
    rows = [(i, 3, 0) for i in range(len(days))]
    past = _packed(h, rows).past("BHM", "09:00", "VT", "1A01", str(DAY))
    assert past and all(d < str(DAY) for d, *_ in past)
    assert {R.day_kind(d) for d, *_ in past} == {"weekday"}


def _packed(h, rows):
    import sqlite3
    import zlib

    import numpy as np

    a = np.array(rows, R.DAY)
    h.con = sqlite3.connect(":memory:")
    h.con.execute("CREATE TABLE history (crs, hm, toc, headcode, days)")
    raw = b"".join(a[k].tobytes() for k in R.DAY.names)
    h.con.execute("INSERT INTO history VALUES ('BHM','09:00','VT','1A01',?)", (zlib.compress(raw),))
    return h


def test_a_summary_counts_each_day_once_and_needs_enough_of_them():
    past = [("2026-10-01", 0, 0)] * 5 + [("2026-10-02", 7, 832), ("2026-10-05", 20, 832)] + [("2026-10-06", R.GONE, CREW)]  # fmt: skip
    s = R.summary(past, "weekday", strip=True)
    assert (s["on_time"], s["late"], s["very_late"], s["cancelled"], s["cancelled_for_crew"]) == (5, 2, 1, 1, 1)  # fmt: skip
    assert s["on_time"] + s["late"] + s["cancelled"] == s["days"] == 8
    assert s["reasons"][0] == {"text": "a fault with the signalling system", "n": 2}
    assert s["strip"][-1] == {"day": "2026-10-06", "late_min": None, "cancelled": True, "why": "a shortage of train crew"}  # fmt: skip
    assert R.summary(past[:7], "weekday") is None


def _history(tmp_path, monkeypatch, late_reason=None):
    """Nine earlier days made from the same small timetable, one of them cancelled."""
    make = tmp_path / "days"
    make.mkdir()
    files, days = [], [DAY - timedelta(days=k) for k in range(9, 0, -1)]
    for i, d in enumerate(days):
        f = make / f"{d}.parquet"
        gone = i == 8
        df = pd.DataFrame([{"crs": "EUS", "hm": "11:40", "toc": "VT", "headcode": "1A01", "day": d,
                            "late": R.GONE if gone else i, "why": CREW if gone else 0}])  # fmt: skip
        pq.write_table(pa.Table.from_pandas(df, preserve_index=False), f)
        files.append(f)
    monkeypatch.setattr(R, "MIN_DAYS", 5)
    R.pack(files, days, tmp_path / "history.sqlite")
    monkeypatch.setattr(G, "HISTORY", tmp_path / "history.sqlite")


def test_one_day_of_arrivals_is_read_with_lateness_and_reasons(day, tmp_path):
    n = R.day_stops(day, DAY, day / "st.parquet", tmp_path / "one.parquet") if _with_actuals(day) else 0  # fmt: skip
    df = pd.read_parquet(tmp_path / "one.parquet").set_index(["crs", "hm"])
    assert n == len(df)
    assert df.loc[("BHM", "10:00"), "late"] == 6  # 09:06 UTC against 09:00, shown as UK time
    assert df.loc[("EUS", "11:40"), "late"] == R.GONE
    assert ("MAN", "11:30") not in df.index  # nobody reported it, so it is not known


def _with_actuals(root) -> bool:
    df = pd.DataFrame([{"rid": IN, "tpl": "NEWST", "event": "arr", "pt_arr": pd.Timestamp("2026-10-08 09:00", tz="UTC"),
                        "actual": pd.Timestamp("2026-10-08 09:06", tz="UTC"), "split": "train_pool"}])  # fmt: skip
    d = root / "stop_actuals" / f"service_date={DAY}"
    d.mkdir(parents=True)
    pq.write_table(pa.Table.from_pandas(df, preserve_index=False), d / "x.parquet")
    return True


@pytest.mark.parametrize("split", ["fresh_test", "oot_week"])
def test_days_kept_for_a_test_give_nothing(tmp_path, split):
    make_day(tmp_path, split=split)
    _with_actuals(tmp_path)
    assert R.day_stops(tmp_path, DAY, tmp_path / "st.parquet", tmp_path / "no.parquet") == 0


def test_visitors_a_few_seconds_apart_share_what_was_read(client, monkeypatch):
    client("08:45")
    reads = []
    real = A.board().train
    monkeypatch.setattr(A.board(), "train", lambda *a: reads.append(a) or real(*a))
    for now in (E("08:45"), E("08:45") + 10, E("08:45") + 3, E("08:45") + 12):
        A.known_train(IN, now)
    assert len(reads) == 2
    for k in range(9):
        A.known_train(IN, E("08:46") + 10 * k)
    assert len(A._trains) <= 3


def test_a_train_shows_its_own_record(client, tmp_path, monkeypatch):
    _history(tmp_path, monkeypatch)
    d = client("08:45").get(f"/api/train/{OUT}?to=EUS").json()
    r = d["record"]
    assert d["record_at"] == "London Euston"
    assert (
        r["days"] == 7 and r["cancelled"] == r["cancelled_for_crew"] == 1
    )  # the weekend is left out
    row = client("08:45").get("/api/trains?from=BHM&to=EUS").json()["trains"][0]
    assert row["record"]["days"] == 7 and "strip" not in row["record"]


def test_without_past_days_nothing_is_claimed(client, tmp_path, monkeypatch):
    monkeypatch.setattr(G, "HISTORY", tmp_path / "none.sqlite")
    c = client("08:45")
    assert c.get(f"/api/train/{OUT}").json()["record"] is None
    u = c.get("/api/usual?from=BHM&to=EUS").json()
    assert u["trains"] == [] and u["hours"] == [] and u["journeys"] == 0


def test_a_route_adds_up_its_trains_by_hour(client, tmp_path, monkeypatch):
    _history(tmp_path, monkeypatch)
    u = client("08:45").get("/api/usual?from=BHM&to=EUS").json()
    assert [h["hour"] for h in u["hours"]] == [10]  # 09:20 UTC is 10:20 in the UK
    h = u["hours"][0]
    assert h["on_time"] + h["late"] + h["cancelled"] == h["days"] == u["journeys"] == 7
    assert u["reasons"] == [{"text": "a shortage of train crew", "n": 1}]


def test_a_station_board_shows_what_can_still_be_caught(client):
    b = client("08:45").get("/api/board?station=bhm").json()
    assert {t["rid"] for t in b["trains"]} == {IN, OUT}
    out = next(t for t in b["trains"] if t["rid"] == OUT)
    assert out["other_end"]["name"] == "London Euston" and out["stop"]["platform"] == "3"
    arr = client("08:45").get("/api/board?station=BHM&kind=arr").json()["trains"]
    assert [t["other_end"]["name"] for t in arr] == ["Bristol Temple Meads"]
    # the cancellation came at 09:10 and must not show before it
    late = client("09:12").get("/api/board?station=BHM").json()["trains"]
    assert next(t for t in late if t["rid"] == OUT)["stop"]["status"] == "cancelled"
    assert out["stop"]["status"] != "cancelled"


def test_a_reason_is_given_only_while_it_applies():
    call = {"arr": 0, "dep": None, "arr_actual": None, "arr_est": 600, "arr_delayed": False, "cancelled": 0}  # fmt: skip
    t = {"cancel_reason": None, "late_reason": 832, "calls": [call]}
    assert G.why(t) == {"text": "a fault with the signalling system", "crew": False, "for": "late"}
    assert G.why({**t, "calls": [{**call, "arr_est": 60}]}) is None  # it caught up
    gone = {**t, "cancel_reason": CREW, "calls": [{**call, "cancelled": 1}]}
    assert G.why(gone)["for"] == "cancelled" and G.why(gone)["crew"]
    assert G.why({**gone, "cancel_reason": UNNAMED})["text"] is None
    assert G.why({**gone, "cancel_reason": None}) is None  # a late reason doesn't explain it


def test_the_last_way_home_leaves_out_cancelled_trains(client):
    d = client("08:45").get("/api/last?from=BHM&to=EUS").json()
    assert [x["rids"] for x in d["last"]] == [[OUT]]
    assert client("09:12").get("/api/last?from=BHM&to=EUS").json()["last"] == []


def test_the_network_page_counts_only_what_is_known(client):
    before, after = (client(t).get("/api/network").json() for t in ("08:45", "09:12"))
    assert before["cancelled"] == 0 and after["cancelled"] == 1
    assert before["trains"] == sum(c["trains"] for c in before["companies"])


def test_places_come_from_the_list_and_only_for_stations_we_have(client, tmp_path, monkeypatch):
    f = tmp_path / "places.json"
    f.write_text(json.dumps([{"crsCode": "BHM", "lat": 52.47782, "long": -1.89821, "stationName": "x"},
                             {"crsCode": "QQQ", "lat": 1, "long": 1, "stationName": "y"}]))  # fmt: skip
    G._places.cache_clear()
    monkeypatch.setattr(G, "PLACES", f)
    assert client("08:45").get("/api/places").json() == {"places": [["BHM", "Birmingham New Street", 52.4778, -1.8982]]}  # fmt: skip
    G._places.cache_clear()


@pytest.mark.parametrize("path", ["board?station=ZZZ", "board?station=B%27M", "board?station=BHM&kind=x",
                                  "usual?from=BHM&to=BHM", "last?from=BHM", "usual?from=ZZZ&to=BHM"])  # fmt: skip
def test_bad_requests_are_refused(client, path):
    assert client("08:45").get(f"/api/{path}").status_code in (404, 422)


def test_the_app_can_be_installed_and_loads_nothing_from_elsewhere(client):
    c = client("08:45")
    m = c.get("/manifest.webmanifest").json()
    assert m["display"] == "standalone" and {"192x192", "512x512"} <= {
        i["sizes"] for i in m["icons"]
    }
    for i in m["icons"]:
        assert c.get("/" + i["src"]).content[:4] == b"\x89PNG"
    r = c.get("/")
    assert (
        "geolocation=(self)" in r.headers["permissions-policy"]
        and "payment=()" in r.headers["permissions-policy"]
    )
    assert "default-src 'self'" in r.headers["content-security-policy"]
    text = "".join((STATIC / f).read_text() for f in ("index.html", "app.js", "more.js", "sw.js"))
    text = re.sub(r'<a [^>]*href="https://[^"]*"', "", text)  # a link loads nothing until pressed
    assert not re.search(r"""(src|href|fetch\(|import)\s*[=(]?\s*["']https?://""", text)
    assert "innerHTML" not in text and "eval(" not in text
    # every file the service worker keeps has to exist, or it never installs
    kept = re.search(r"const FILES = \[(.*?)\]", (STATIC / "sw.js").read_text())[1]
    for f in re.findall(r'"([^"]+)"', kept):
        assert c.get("/" + f.lstrip("/")).status_code == 200

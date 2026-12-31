"""What has to hold before the site is opened to the public."""

# ruff: noqa: E501, F811
import io
import re
import sqlite3
import tarfile
from pathlib import Path

import httpx
import pytest
import yaml

from rail_risk.passenger import api as A
from rail_risk.passenger import backup as B
from rail_risk.passenger import journeys as J
from rail_risk.passenger import push as N
from rail_risk.passenger import run as RUN
from rail_risk.passenger import watch as W
from rail_risk.passenger.live import from_json
from test_passenger import OUT, E, client, day  # noqa: F401
from test_passenger_live import live, msg, ref, timetable  # noqa: F401

ROOT = Path(__file__).parents[1]
STATIC = ROOT / "src/rail_risk/passenger/static"


def test_help_for_a_cancelled_train_survives_a_choice_with_no_likely_end(client, monkeypatch):
    real = A.options_for

    def unsure(*a, **k):
        got = real(*a, **k)
        return [{**t, "id": f"{i}{t['id'][1:]}", "cancelled": False,
                 "likely": E("10:40") if i else None}
                for i, t in enumerate(got * 2)]  # fmt: skip

    params = {"from": "BHM", "to": "EUS", "mine": OUT}
    monkeypatch.setattr(A, "options_for", unsure)
    r = client("09:10").get("/api/options", params=params)
    assert r.status_code == 200 and len(r.json()["others"]) == 2
    assert [x["id"][0] for x in r.json()["others"]] == ["1", "0"]  # the unsure one last


def test_a_choice_with_a_likely_end_is_picked_before_one_without():
    lost = {"cancelled": True, "start": {"dep": 100}}
    none, some = {"id": "a", "leaves": 200, "likely": None}, {"id": "b", "leaves": 200, "likely": 900}  # fmt: skip
    assert J.advise(lost, [none, some])["pick"]["id"] == "b"
    assert J.advise(lost, [none])["pick"]["id"] == "a"


@pytest.fixture
def on_live(live, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(A, "BOARD", tmp_path / "live.sqlite")
    monkeypatch.setattr(A, "_local", type("L", (), {})())
    return live


def test_a_live_night_goes_on_past_midnight_and_then_says_why_not(on_live):
    on_live.take(from_json(msg("03:00:00", schedule=timetable())))
    on_live.commit()
    midnight = E("23:00")  # in the UK, by summer time
    assert A.window("2026-10-09T00:20", 120, E("21:00"))[0] == midnight + 20 * 60
    with pytest.raises(A.HTTPException) as e:
        A.window("2026-10-09T09:00", 120, E("08:00"))
    assert e.value.status_code == 422 and "overnight" in e.value.detail


def test_an_empty_live_board_says_to_wait(on_live):
    on_live.commit()
    with pytest.raises(A.HTTPException) as e:
        A.window("2026-10-08T09:00", 120, E("08:00"))
    assert e.value.status_code == 503


def test_a_silent_night_counts_as_trains_missing_until_it_is_filled(on_live):
    on_live.take(from_json(msg("03:00:00", schedule=timetable())))
    since = E("00:30") - 86400
    on_live.con.execute("UPDATE meta SET v = ? WHERE k = 'since'", (str(since),))
    first = E("00:00") // 60  # one in the morning in the UK
    on_live.con.execute("DELETE FROM minutes")
    fill = lambda a, b: on_live.con.executemany("INSERT OR IGNORE INTO minutes VALUES (?)", [(first + m,) for m in range(a, b)])  # noqa: E731, E501  # fmt: skip
    fill(0, 30)
    fill(90, 240)
    on_live.commit()
    assert A.partial(E("08:00"))
    fill(30, 90)
    on_live.commit()
    assert not A.partial(E("08:00"))


def test_health_is_200_only_when_the_data_is_fresh_and_whole(client, monkeypatch):
    c = client("09:10")
    fresh = {"stale": False, "stale_reason": None, "partial": False}
    stopped = {"stale": True, "stale_reason": "x"}
    for change, code in (({}, 200), (stopped, 503), ({"partial": True}, 503),
                         ({"partial": True, "filled": True}, 200)):  # fmt: skip
        monkeypatch.setattr(A, "freshness", lambda now, c=change: {**fresh, **c})
        r = c.get("/api/health")
        assert r.status_code == code and r.json()["ok"] == (code == 200)

    def broken(now):
        raise sqlite3.OperationalError("no such file")

    monkeypatch.setattr(A, "freshness", broken)
    assert c.get("/api/health").status_code == 503


def test_there_are_no_public_api_pages(client):
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client("09:10").get(path).status_code == 404


def test_newer_addresses_of_one_home_count_as_one():
    assert A.visitor("2001:db8:1:2::5") == A.visitor("2001:db8:1:2:ffff::9")
    assert A.visitor("2001:db8:1:3::5") != A.visitor("2001:db8:1:2::5")
    assert A.visitor("192.0.2.7") == "192.0.2.7" and A.visitor("testclient") == "testclient"


def test_one_visitor_cannot_take_every_alert(monkeypatch):
    monkeypatch.setattr(N, "MOST_PER_HOUR", 2)
    monkeypatch.setattr(N.time, "time", lambda: 7200.0)
    N._new.update(hour=0, by={})
    assert [N.too_many_new("a") for _ in range(3)] == [False, False, True]
    assert not N.too_many_new("b")
    monkeypatch.setattr(N.time, "time", lambda: 10800.0)
    assert not N.too_many_new("a")
    N._new.update(hour=0, by={})


def test_a_public_site_has_to_say_who_runs_it(monkeypatch):
    monkeypatch.setenv("RAIL_SITE", "https://example.org")
    for k in ("RAIL_OPERATED_BY", "RAIL_CONTACT"):
        monkeypatch.delenv(k, raising=False)
    with pytest.raises(SystemExit, match="RAIL_CONTACT"):
        RUN.serve_live(None)


def test_requests_are_not_logged(monkeypatch):
    from types import SimpleNamespace

    got = {}
    monkeypatch.setattr(RUN.uvicorn, "run", lambda *a, **k: got.update(k))
    RUN.site(SimpleNamespace(host="127.0.0.1", port=1, workers=1))
    assert got["access_log"] is False


def test_a_fault_is_sent_outside_and_the_address_never_shown(monkeypatch, tmp_path, capsys):
    sent = []

    def post(url, content, timeout):
        sent.append((url, content))
        return httpx.Response(500 if len(sent) > 1 else 200, request=httpx.Request("POST", url))

    monkeypatch.setattr(W, "OUTSIDE", "https://example.org/secret-topic")
    monkeypatch.setattr(W.sys, "platform", "linux")
    monkeypatch.setattr(W.httpx, "post", post)
    W.tell(["It has stopped."], tmp_path / "log")
    W.tell(["It has stopped."], tmp_path / "log")
    assert sent[0][1] == b"It has stopped."
    out = capsys.readouterr()
    assert "could not be sent" in out.err and "secret-topic" not in out.err + out.out


# ---- backup


def _site(root: Path) -> dict[str, Path]:
    p = {"push_key.pem": root / "push_key.pem", "history.sqlite": root / "h/history.sqlite",
         "past.sqlite": root / "past.sqlite", "records": root / "records"}  # fmt: skip
    return p


def test_a_backup_brings_everything_back(tmp_path):
    a, b = _site(tmp_path / "a"), _site(tmp_path / "b")
    a["records"].mkdir(parents=True)
    (a["records"] / "2026-10-08.parquet").write_bytes(b"day")
    a["push_key.pem"].write_text("key")
    con = sqlite3.connect(a["past.sqlite"])
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("CREATE TABLE t (x)")
    con.execute("INSERT INTO t VALUES (7)")
    con.commit()  # still open, so the row is only in the file beside it
    out = io.BytesIO()
    assert B.save(out, a) == ["push_key.pem", "past.sqlite", "records"]
    con.close()
    out.seek(0)
    assert B.restore(out, b) == ["push_key.pem", "past.sqlite", "records"]
    assert b["push_key.pem"].read_text() == "key"
    assert b["push_key.pem"].stat().st_mode & 0o777 == 0o600
    assert (b["records"] / "2026-10-08.parquet").read_bytes() == b"day"
    assert sqlite3.connect(b["past.sqlite"]).execute("SELECT x FROM t").fetchall() == [(7,)]


@pytest.mark.parametrize(
    "name",
    ["../x", "/etc/x", "records/../../x.parquet", "other", "records", "push_key.pem/a.parquet"],
)
def test_a_backup_with_a_strange_name_in_it_is_refused(tmp_path, name):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        m = tarfile.TarInfo(name)
        m.size = 1
        tar.addfile(m, io.BytesIO(b"x"))
    out.seek(0)
    with pytest.raises(ValueError, match="doesn't belong"):
        B.restore(out, _site(tmp_path / "b"))


# ---- what is shown, and what is started


def test_every_page_credits_national_rail_and_links_to_privacy():
    page = (STATIC / "index.html").read_text()
    app = (STATIC / "app.js").read_text()
    assert "Powered by National Rail Enquiries" in page and 'href="#/privacy"' in page
    assert 'path === "/privacy"' in app and "Information Commissioner" in app
    assert app.count("Powered by National Rail Enquiries") >= 2  # the chat page, and About


def test_pages_that_sum_up_a_day_hold_back_when_the_list_is_incomplete(client):
    params = {"from": "BHM", "to": "EUS"}
    for path in ("last", "network", "trains"):
        r = client("09:10").get(f"/api/{path}", params={} if path == "network" else params)
        assert "partial" in r.json()["freshness"], path
    more, app = (STATIC / "more.js").read_text(), (STATIC / "app.js").read_text()
    for page in ("lastPage", "networkPage"):
        body = more.split(f"function {page}(")[1].split("export async function")[0]
        assert "d.freshness.partial" in body, page
    assert "!d.freshness.partial && routeHealth" in app and "r.freshness.partial" in app


def test_the_server_command_starts_the_site_and_nothing_else():
    d = yaml.safe_load((ROOT / "docker-compose.yml").read_text())["services"]
    started = {k for k, v in d.items() if "hosted" in v.get("profiles", ["hosted"])}
    assert started == {"site-hosted", "front"}
    assert "env_file" not in d["site-hosted"]  # only the keys it needs


def test_what_the_page_can_ask_for_exists():
    """Each module takes from the others only names they give out."""
    text = {f: (STATIC / f).read_text() for f in ("app.js", "more.js", "tickets.js", "money.js")}
    for f, body in text.items():
        for names, other in re.findall(r'import \{([^}]*)\} from "\./(\w+\.js)"', body):
            for n in (x.strip() for x in names.split(",") if x.strip()):
                given = rf"export (async )?(function|const|let|class) {n}\b"
                assert re.search(given, text[other]), (f, n)


def test_the_model_versions_name_only_what_is_used(client, monkeypatch):
    assert client("09:10").get("/api/status").json()["model_runs"]["arrival"]
    monkeypatch.setattr(A, "LEDGER", None)
    assert client("09:10").get("/api/status").json()["model_runs"]["arrival"] is None

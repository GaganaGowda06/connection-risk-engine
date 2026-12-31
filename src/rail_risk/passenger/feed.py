# ruff: noqa: E501
"""Bring the feed's messages to the live board.

    python -m rail_risk.passenger.feed recorded --start 2026-10-15T23:00 --until 2026-10-16T09:00
    python -m rail_risk.passenger.feed live --go-live

`recorded` plays the capture's own files, which are in the live feed's format, and only days that
are open to read. After --at it keeps to the pace of a clock, so the site beside it behaves as it
would live. `live` connects to the feed with the keys in .env. Nothing is saved but the board, and
that keeps two days. The feed is never told where we are up to: the board holds the place, so the
rows and the place can't disagree.
"""

import argparse
import gzip
import json
import os
import signal
import sys
import time
from collections.abc import Iterator
from datetime import UTC, date, datetime
from pathlib import Path

from rail_risk.ingest import darwin_pport as D
from rail_risk.logging import get_logger
from rail_risk.passenger.board import missed_night
from rail_risk.passenger.clock import LONDON, parse_utc
from rail_risk.passenger.live import LiveBoard, from_json
from rail_risk.passenger.timetable import Timetable

LIVE_BOARD = Path(os.environ.get("RAIL_LIVE_BOARD", "data/interim/passenger/live.sqlite"))
CAPTURE = Path("data/raw/darwin")
COMMIT_S = 1.0  # how long a message can wait before readers see it
TIMETABLE = os.environ.get("RAIL_TIMETABLE", "")  # fills a day whose list was missed
LIST_IS_IN = 4  # by this hour, UK time, the feed has sent the day's list
TOPIC = "prod-1010-Darwin-Train-Information-Push-Port-IIII2_0-JSON"
BOOTSTRAP = "pkc-z3p1v0.europe-west2.gcp.confluent.cloud:9092"


def open_day(day: date) -> bool:
    return D.split_for(day, D.load_stage1_config()) == "train_pool"


def recorded(start: int, until: int, root: Path = CAPTURE) -> Iterator[tuple[int, int, dict]]:
    """(partition, offset, payload) of captured messages, without trains of a closed day."""
    hour = start - start % 3600
    shut: dict[str, bool] = {}
    while hour < until:
        t = datetime.fromtimestamp(hour, UTC)
        for day in {t.date(), t.astimezone(LONDON).date()}:
            if not open_day(day):
                raise PermissionError(f"{day} is kept for a test and can't be played")
        path = root / f"{t:%Y-%m-%d}" / f"{t:%H}.jsonl.gz"
        if path.exists():
            with gzip.open(path, "rb") as f:
                for line in f:
                    r = json.loads(line)
                    if "payload" in r and start <= r["kafka_ts"] / 1000 < until:
                        yield r["partition"], r["offset"], _without_closed(r["payload"], shut)
        hour += 3600


def _without_closed(payload: dict, shut: dict[str, bool]) -> dict:
    """A day's feed also carries trains of the next day, which can be a closed one."""
    ur = payload.get("uR")
    if not isinstance(ur, dict):
        return payload

    def closed(x) -> bool:
        rid = x.get("rid") or (x.get("main") or {}).get("rid") if isinstance(x, dict) else None
        day = D.rid_ssd(rid or "")
        if day is None:
            return False
        if rid[:8] not in shut:
            shut[rid[:8]] = not open_day(day)
        return shut[rid[:8]]

    kept = {k: [x for x in (v if isinstance(v, list) else [v]) if not closed(x)] if isinstance(v, list | dict) else v for k, v in ur.items()}  # fmt: skip
    return {**payload, "uR": kept}


def _names() -> dict[str, str]:
    """How stations are usually written, by their code."""
    path = Path("data/interim/ref/stations.json")
    rows = json.loads(path.read_text()) if path.exists() else []
    return {r["crsCode"]: r["stationName"] for r in rows}


class Feeder:
    """Takes messages, commits every second and forgets old days once a day."""

    def __init__(self, board: LiveBoard, now=time.time) -> None:
        self.board, self.now = board, now
        self.committed = time.monotonic()
        self.cleaned: date | None = None
        self.looked = 0.0
        self.stop = False
        if TIMETABLE and Path(TIMETABLE).exists():
            board.add_places(Timetable(Path(TIMETABLE)).places(), _names())
            board.commit()

    def take(self, part: int, offset: int, payload: dict) -> None:
        self.board.take(from_json(payload), part, offset)

    def tick(self) -> None:
        if time.monotonic() - self.committed < COMMIT_S:
            return
        self.board.commit()
        self.committed = time.monotonic()
        t = datetime.fromtimestamp(self.now(), LONDON)
        # in the quiet hours after the new timetable has come in
        if t.hour >= 4 and self.cleaned != t.date():
            self.cleaned = t.date()
            n = self.board.forget(t.date())
            self.board.commit()
            get_logger("feed").info("old_days_removed", rows=n)
        if TIMETABLE and time.monotonic() - self.looked > 60 and self.now() - self.board.last < 120:
            self.looked = time.monotonic()
            self.fill_gaps(t)

    def fill_gaps(self, t: datetime) -> int | None:
        """Once a day, when its list should be in and wasn't received whole."""
        con = self.board.con
        if t.hour < LIST_IS_IN or con.execute("SELECT 1 FROM meta WHERE k = 'filled' AND v = ?", (str(t.date()),)).fetchone():  # fmt: skip
            return None
        if not missed_night(con, t.timestamp()) or not Path(TIMETABLE).exists():
            return None
        n = self.board.fill(t.date(), Timetable(Path(TIMETABLE)).runs(t.date()))
        self.board.commit()
        get_logger("feed").info("filled_from_timetable", trains=n)
        return n


def play(f: Feeder, start: int, until: int, at: int | None, speed: float, root: Path = CAPTURE) -> None:  # fmt: skip
    """As fast as it goes up to `at`, then no faster than the clock."""
    began = None
    for part, offset, payload in recorded(start, until, root):
        if f.stop:
            return
        if at is not None and "ts" in payload:
            t = D.parse_message_time(payload["ts"])[0] / 1e6
            if t >= at:
                began = began or time.time()
                while (wait := (t - at) / speed - (time.time() - began)) > 0 and not f.stop:
                    f.tick()
                    time.sleep(min(wait, 0.25))
        f.take(part, offset, payload)
        f.tick()


def listen(f: Feeder) -> int:
    """The live feed. It reconnects by itself; only a refused sign-in ends it."""
    from confluent_kafka import OFFSET_BEGINNING, Consumer, KafkaError

    from rail_risk.config import Settings

    log, s = get_logger("feed"), Settings()
    if not (s.rdm_darwin_user and s.rdm_darwin_password and s.rdm_darwin_group):
        log.error("feed_keys_missing", need="RAIL_RDM_DARWIN_USER, _PASSWORD and _GROUP in .env")
        return 2

    def place(consumer, parts) -> None:
        for p in parts:
            due = f.board.next_offset(p.partition)
            p.offset = OFFSET_BEGINNING if due is None else due
        consumer.assign(parts)

    c = Consumer({
        "bootstrap.servers": BOOTSTRAP, "security.protocol": "SASL_SSL", "sasl.mechanisms": "PLAIN",
        "sasl.username": s.rdm_darwin_user.get_secret_value(),
        "sasl.password": s.rdm_darwin_password.get_secret_value(),
        "group.id": s.rdm_darwin_group, "auto.offset.reset": "earliest", "enable.auto.commit": False,
        "reconnect.backoff.ms": 500, "reconnect.backoff.max.ms": 30000, "socket.keepalive.enable": True,
        "error_cb": lambda e: log.warning("feed_error", code=e.name()),
    })  # fmt: skip
    refused = {KafkaError._AUTHENTICATION, KafkaError.TOPIC_AUTHORIZATION_FAILED,
               KafkaError.GROUP_AUTHORIZATION_FAILED, KafkaError.UNKNOWN_TOPIC_OR_PART}  # fmt: skip
    c.subscribe([TOPIC], on_assign=place)
    try:
        while not f.stop:
            m = c.poll(0.5)
            if m is not None and m.error():
                if m.error().code() in refused:
                    log.error("feed_refused", code=m.error().name())
                    return 2
            elif m is not None:
                try:
                    payload = json.loads(json.loads(m.value())["bytes"])
                except (ValueError, KeyError, TypeError):
                    f.board.counts["unreadable"] += 1
                    continue
                f.take(m.partition(), m.offset(), payload)
            f.tick()
    finally:
        c.close()
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("source", choices=["recorded", "live"])
    ap.add_argument("--start", help="first minute to play, UTC")
    ap.add_argument("--until", help="last minute to play, UTC")
    ap.add_argument("--at", help="keep to the clock from this minute on")
    ap.add_argument("--speed", type=float, default=1.0)
    ap.add_argument("--board", type=Path, default=LIVE_BOARD)
    ap.add_argument("--go-live", action="store_true", help="really connect to the feed")
    args = ap.parse_args()
    if args.source == "live" and not args.go_live:
        ap.error(
            "live shows today's trains, and days after 2026-12-21 are kept for the next final test: add --go-live once that is agreed"
        )
    if args.source == "recorded" and not (args.start and args.until):
        ap.error("recorded needs --start and --until")
    f = Feeder(LiveBoard(args.board))
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: setattr(f, "stop", True))
    try:
        if args.source == "live":
            return listen(f)
        start, until = parse_utc(args.start), parse_utc(args.until)
        at = parse_utc(args.at) if args.at else None
        f.now = lambda: start  # a replay forgets nothing
        f.cleaned = datetime.fromtimestamp(start, LONDON).date()
        play(f, start, until, at, args.speed)
        return 0
    finally:
        f.board.close()
        print(dict(f.board.counts), file=sys.stderr)


if __name__ == "__main__":
    sys.exit(main())

# ruff: noqa: E501, S608
"""Alerts to a phone when the page is closed, by the web's own push standard.

A follower's browser gives an address at its maker's push service and a key only that browser can
read with. We keep those and the journey until the journey ends, and nothing about who they are.
The message is sealed for that browser (RFC 8291), so the push service carries it but can't read
it, and signed with this site's own key (RFC 8292).

    python -m rail_risk.passenger.push     # looks at every followed journey, every 20 seconds
"""

import base64
import json
import os
import secrets
import sqlite3
import struct
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi import Path as UrlPath
from pydantic import BaseModel, Field

from rail_risk.logging import get_logger

KEY = Path(os.environ.get("RAIL_PUSH_KEY", "data/interim/passenger/push_key.pem"))
STORE = Path(os.environ.get("RAIL_ALERTS", "data/interim/passenger/alerts.sqlite"))
# who to ask about this site's alerts, for the push services: the site's own https address
SITE = os.environ.get("RAIL_SITE", "")
# Browsers only ever give an address at one of these. Anything else would have us call a stranger.
SERVICES = ("fcm.googleapis.com", "web.push.apple.com", "updates.push.services.mozilla.com")
SERVICE_ENDINGS = (".push.apple.com", ".push.services.mozilla.com", ".notify.windows.com")
EVERY_S = 20
KEEP_S = 12 * 3600  # a followed journey is dropped after this, whatever happened
TTL_S = 600  # an alert older than this is no use, so the push service drops it
MOST_PER_PHONE, MOST = 5, 5_000
MOST_PER_HOUR = 60  # new journeys from one visitor, in one process
TRIES = 8


def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def point(key: ec.EllipticCurvePublicKey) -> bytes:
    return key.public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )


def site_key(path: Path | None = None) -> ec.EllipticCurvePrivateKey:
    """This site's signing key, made once. Losing it means that followers have to ask again."""
    path = path or KEY
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        pem = ec.generate_private_key(ec.SECP256R1()).private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())  # fmt: skip
        try:
            with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
                f.write(pem)
        except FileExistsError:
            pass  # another worker made it first
    return serialization.load_pem_private_key(path.read_bytes(), None)


def _hkdf(salt: bytes, secret: bytes, info: bytes, n: int) -> bytes:
    return HKDF(hashes.SHA256(), n, salt, info).derive(secret)


def seal(text: bytes, p256dh: bytes, auth: bytes, mine: ec.EllipticCurvePrivateKey | None = None, salt: bytes | None = None) -> bytes:  # fmt: skip
    """RFC 8291: only the browser that made p256dh and auth can open it."""
    mine = mine or ec.generate_private_key(ec.SECP256R1())
    salt = salt or secrets.token_bytes(16)
    theirs = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), p256dh)
    ours = point(mine.public_key())
    ikm = _hkdf(auth, mine.exchange(ec.ECDH(), theirs), b"WebPush: info\x00" + p256dh + ours, 32)
    key = _hkdf(salt, ikm, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = _hkdf(salt, ikm, b"Content-Encoding: nonce\x00", 12)
    return salt + struct.pack("!IB", 4096, len(ours)) + ours + AESGCM(key).encrypt(nonce, text + b"\x02", None)  # fmt: skip


def signed(endpoint: str, key: ec.EllipticCurvePrivateKey, now: float) -> str:
    """RFC 8292: a short note, signed by this site, for one push service."""
    u = urlsplit(endpoint)
    claims = {"aud": f"{u.scheme}://{u.netloc}", "exp": int(now) + 12 * 3600}
    if SITE:
        claims["sub"] = SITE
    parts = [
        b64(json.dumps(x, separators=(",", ":")).encode())
        for x in ({"typ": "JWT", "alg": "ES256"}, claims)
    ]
    r, s = decode_dss_signature(key.sign(".".join(parts).encode(), ec.ECDSA(hashes.SHA256())))
    token = ".".join([*parts, b64(r.to_bytes(32, "big") + s.to_bytes(32, "big"))])
    return f"vapid t={token}, k={b64(point(key.public_key()))}"


def allowed(endpoint: str) -> bool:
    try:
        u = urlsplit(endpoint)
        host, port = (u.hostname or "").lower(), u.port
    except ValueError:
        return False
    return (u.scheme == "https" and port in (None, 443) and not u.username and not u.password
            and (host in SERVICES or host.endswith(SERVICE_ENDINGS)))  # fmt: skip


# ---- who follows what


def store(path: Path | None = None) -> sqlite3.Connection:
    path = path or STORE
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=10, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA secure_delete=ON")  # a journey that is over leaves nothing in the file
    con.execute(
        "CREATE TABLE IF NOT EXISTS follows (id TEXT PRIMARY KEY, endpoint TEXT, p256dh TEXT, auth TEXT, "
        "mine TEXT, origin TEXT, dest TEXT, told TEXT DEFAULT '[]', until REAL, tries INT DEFAULT 0, extra INT DEFAULT 0)"
    )
    if "extra" not in {r["name"] for r in con.execute("PRAGMA table_info(follows)")}:
        try:
            con.execute("ALTER TABLE follows ADD COLUMN extra INT DEFAULT 0")
        except sqlite3.OperationalError:
            pass  # another process has just added it
    os.chmod(path, 0o600)
    return con


class Keys(BaseModel):
    p256dh: str = Field(min_length=80, max_length=100)
    auth: str = Field(min_length=16, max_length=32)


class Phone(BaseModel):
    endpoint: str = Field(max_length=1000)
    keys: Keys


class Follow(BaseModel):
    phone: Phone
    mine: str = Field(pattern=r"^\d{15}(-\d{15}-[A-Za-z]{3})?$")
    origin: str = Field(alias="from", pattern=r"^[A-Za-z]{3}$")
    dest: str = Field(alias="to", pattern=r"^[A-Za-z]{3}$")
    told: list[str] = Field(default=[], max_length=20)
    extra: int = Field(default=0, ge=0, le=30)  # minutes wanted on top at the change


_new: dict = {"hour": 0, "by": {}}


def too_many_new(address: str) -> bool:
    """One visitor can't take every place. Counted in memory for the hour, and never stored."""
    hour = int(time.time() // 3600)
    if _new["hour"] != hour:
        _new.update(hour=hour, by={})
    _new["by"][address] = _new["by"].get(address, 0) + 1
    return _new["by"][address] > MOST_PER_HOUR


def forgotten(con: sqlite3.Connection) -> None:
    """What was deleted also leaves the file beside the database, where it was first written."""
    con.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()


def add(app: FastAPI, A) -> None:
    @app.get("/api/alerts/key")
    def key() -> dict:
        """What a browser needs to ask for alerts. Null when this site doesn't send any."""
        return {"key": b64(point(site_key().public_key())) if SITE else None}

    @app.post("/api/alerts")
    def follow(f: Follow, request: Request) -> dict:
        if not SITE:
            raise HTTPException(503, "This site can't send alerts to a closed phone.")
        if not allowed(f.phone.endpoint):
            raise HTTPException(422, "That isn't the address of a browser's push service.")
        if too_many_new(A.visitor(request.client.host if request.client else "")):
            raise HTTPException(429, "Too many alerts were asked for from this address. Try again in an hour.")  # fmt: skip
        try:
            p, a = unb64(f.phone.keys.p256dh), unb64(f.phone.keys.auth)
            seal(b"", p, a)
        except ValueError as e:
            raise HTTPException(422, "Those aren't a browser's push keys.") from e
        o, d = A.stations_asked(f.origin, f.dest)
        A._mine(f.mine, o, d, A.clock().now())  # refuses a journey we can't follow
        con = store()
        try:
            con.execute("BEGIN IMMEDIATE")
            con.execute("DELETE FROM follows WHERE until < ?", (time.time(),))
            phone = con.execute(
                "SELECT count(*) FROM follows WHERE endpoint = ?", (f.phone.endpoint,)
            ).fetchone()[0]
            total = con.execute("SELECT count(*) FROM follows").fetchone()[0]
            if phone >= MOST_PER_PHONE or total >= MOST:
                con.execute("COMMIT")
                raise HTTPException(
                    429, "Too many journeys are being followed. Stop following one first."
                )
            ident = secrets.token_urlsafe(24)
            con.execute(
                "INSERT INTO follows (id, endpoint, p256dh, auth, mine, origin, dest, told, until, extra) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (ident, f.phone.endpoint, f.phone.keys.p256dh, f.phone.keys.auth, f.mine.upper(), o, d, json.dumps(f.told), time.time() + KEEP_S, f.extra),
            )  # fmt: skip
            con.execute("COMMIT")
        finally:
            con.close()
        return {"id": ident}

    @app.delete("/api/alerts/{ident}")
    def forget(ident: str = UrlPath(pattern=r"^[A-Za-z0-9_-]{20,60}$")) -> dict:
        con = store()
        n = con.execute("DELETE FROM follows WHERE id = ?", (ident,)).rowcount
        forgotten(con)
        con.close()
        return {"removed": n}

    @app.get("/api/alerts/{ident}")
    def still(ident: str = UrlPath(pattern=r"^[A-Za-z0-9_-]{20,60}$"), mine: str | None = Query(None, pattern=r"^\d{15}(-\d{15}-[A-Za-z]{3})?$")) -> dict:  # fmt: skip
        """Whether a journey is still being watched for this phone."""
        con = store()
        r = con.execute("SELECT mine FROM follows WHERE id = ? AND until >= ?", (ident, time.time())).fetchone()  # fmt: skip
        con.close()
        return {"on": r is not None and (mine is None or r["mine"] == mine.upper())}


# ---- looking at every journey


def sweep(A, send, con: sqlite3.Connection, wall=time.time) -> dict:
    """One look at every followed journey. An alert counts as told only once it was accepted."""
    n = {"looked": 0, "sent": 0, "ended": 0, "failed": 0}
    before = con.total_changes
    con.execute("DELETE FROM follows WHERE until < ?", (wall(),))
    seen: dict[tuple, dict | None] = {}
    for r in con.execute("SELECT * FROM follows").fetchall():
        n["looked"] += 1
        ask = (r["mine"], r["origin"], r["dest"], r["extra"] or 0)
        if ask not in seen:
            try:
                A.EXTRA.set(ask[3])
                seen[ask] = A.watch(*ask[:3])
            except HTTPException as e:
                seen[ask] = None if e.status_code in (404, 422) else {}
            except Exception as e:  # one odd journey must not stop everybody's alerts
                get_logger("push").warning("journey_not_read", error=type(e).__name__)
                seen[ask] = {}
            finally:
                A.EXTRA.set(0)
        w = seen[ask]
        if w == {}:
            continue  # the trouble is ours: look again next time
        if w is None or w["stage"] == "arrived":
            con.execute("DELETE FROM follows WHERE id = ?", (r["id"],))
            n["ended"] += 1
            continue
        if w["mine"] != r["mine"]:  # they are on their second train now
            con.execute(
                "UPDATE follows SET mine = ?, origin = ? WHERE id = ?",
                (w["mine"], w["from"]["crs"], r["id"]),
            )
        a, told = w["alert"], json.loads(r["told"])
        if a is None or w["freshness"]["stale"] or a["key"] in told:
            continue
        got = send(
            r,
            {
                **a["words"],
                "url": f"/#/follow?mine={w['mine']}&from={w['from']['crs']}&to={w['to']['crs']}",
            },
        )
        if got == "sent":
            con.execute(
                "UPDATE follows SET told = ?, tries = 0 WHERE id = ?",
                (json.dumps([*told, a["key"]]), r["id"]),
            )
        elif got == "gone" or r["tries"] + 1 >= TRIES:
            con.execute("DELETE FROM follows WHERE id = ?", (r["id"],))
        else:
            con.execute("UPDATE follows SET tries = tries + 1 WHERE id = ?", (r["id"],))
        n["sent" if got == "sent" else "failed"] += 1
    if con.total_changes > before:
        forgotten(con)
    return n


class Sender:
    def __init__(self, client: httpx.Client | None = None) -> None:
        self.client = client or httpx.Client(timeout=10, follow_redirects=False)
        self.key = site_key()

    def __call__(self, r: sqlite3.Row, said: dict) -> str:
        """sent, gone (the browser gave up its address) or later."""
        if not allowed(r["endpoint"]):
            return "gone"
        try:
            body = seal(json.dumps(said).encode(), unb64(r["p256dh"]), unb64(r["auth"]))
            got = self.client.post(r["endpoint"], content=body, headers={
                "Content-Encoding": "aes128gcm", "Content-Type": "application/octet-stream", "TTL": str(TTL_S),
                "Urgency": "high", "Topic": "journey", "Authorization": signed(r["endpoint"], self.key, time.time())})  # fmt: skip
        except (httpx.HTTPError, ValueError, InvalidTag):
            return "later"
        if got.is_success:
            return "sent"
        return "gone" if got.status_code in (404, 410) else "later"


def main() -> int:
    from rail_risk.passenger import api as A

    log = get_logger("push")
    if not SITE.startswith("https://"):
        log.error("alerts_off", need="RAIL_SITE, this site's own https address")
        return 2
    send, con = Sender(), store()
    log.info("alerts_on")
    while True:
        began = time.monotonic()
        try:
            n = sweep(A, send, con)
            if n["sent"] or n["failed"]:
                log.info("alerts", **n)
        except (HTTPException, sqlite3.Error) as e:
            log.warning("sweep_failed", error=type(e).__name__)
        time.sleep(max(1.0, EVERY_S - (time.monotonic() - began)))


if __name__ == "__main__":
    sys.exit(main())

"""A copy of what the server can't make again: its signing key and the train records.

    python -m rail_risk.passenger.backup save > site-backup.tgz
    python -m rail_risk.passenger.backup restore < site-backup.tgz

Both go through the terminal, so that the copy can be kept on another computer. Followed journeys
are left out on purpose: they are personal, and are over within 12 hours. The file holds the key
that signs alerts, so keep it private.
"""

import argparse
import shutil
import sqlite3
import sys
import tarfile
import tempfile
from pathlib import Path
from typing import BinaryIO

from rail_risk.passenger.push import KEY
from rail_risk.passenger.records import FOLDER, HISTORY, PAST, PLATFORMS


def parts() -> dict[str, Path]:
    return {
        "push_key.pem": KEY, "history.sqlite": HISTORY, "past.sqlite": PAST,
        "platforms.sqlite": PLATFORMS, "records": FOLDER,
    }  # fmt: skip


def save(out: BinaryIO, places: dict[str, Path]) -> list[str]:
    """Everything that is there. A database is copied whole even while it is being written to."""
    kept = []
    with tarfile.open(fileobj=out, mode="w|gz") as tar:
        for name, path in places.items():
            if not path.exists():
                continue
            if path.suffix == ".sqlite":
                with tempfile.TemporaryDirectory(dir=path.parent) as d:
                    copy = Path(d) / name
                    a, b = sqlite3.connect(f"file:{path}?mode=ro", uri=True), sqlite3.connect(copy)
                    try:
                        a.backup(b)
                    finally:
                        a.close()
                        b.close()
                    tar.add(copy, name)
            elif path.is_dir():
                for f in sorted(path.glob("*.parquet")):
                    tar.add(f, f"{name}/{f.name}")
            else:
                tar.add(path, name)
            kept.append(name)
    return kept


def restore(source: BinaryIO, places: dict[str, Path]) -> list[str]:
    """Puts the files back. A name we don't know stops it, and each file is moved in whole."""
    back = []
    with tarfile.open(fileobj=source, mode="r|gz") as tar:
        for m in tar:
            top, _, rest = m.name.partition("/")
            flat = not rest or ("/" not in rest and rest.endswith(".parquet") and top == "records")
            if not m.isfile() or top not in places or not flat or (top == "records") != bool(rest):
                raise ValueError(f"{m.name!r} doesn't belong in a backup of this site")
            to = places[top] / rest if rest else places[top]
            to.parent.mkdir(parents=True, exist_ok=True)
            new = to.with_name(to.name + ".restoring")
            new.unlink(missing_ok=True)
            new.touch(0o600)
            with new.open("wb") as f:
                shutil.copyfileobj(tar.extractfile(m), f)
            new.replace(to)
            if top not in back:
                back.append(top)
    return back


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("do", choices=["save", "restore"])
    a = ap.parse_args()
    if a.do == "save":
        done = save(sys.stdout.buffer, parts())
    else:
        done = restore(sys.stdin.buffer, parts())
    print(f"{a.do}: {', '.join(done) or 'nothing was there'}", file=sys.stderr)
    return 0 if done else 1


if __name__ == "__main__":
    sys.exit(main())

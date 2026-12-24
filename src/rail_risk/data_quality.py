"""Data-quality verdicts for archive days, before anything is parsed or scored.

A day is judged on its files only (present, intact, about the usual size), so the check can run on
the unseen months without looking at how any train performed. The reference size of an hour is the
median of the same weekday type and local hour over the reference days.
"""

import statistics
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

from rail_risk.baselines.split import expected_labels, is_complete

GZIP_MAGIC = b"\x1f\x8b"
MIN_BYTES = 200  # an empty gzip is about 20 bytes
SMALL = 0.4  # an hour under this share of its usual size is suspect
DAY_HOURS = range(6, 23)  # sizes at night swing too much to judge


@dataclass
class DayQuality:
    day: date
    expected: int
    present: int
    missing_hours: list[int] = field(default_factory=list)
    broken_hours: list[int] = field(default_factory=list)
    small_hours: list[int] = field(default_factory=list)
    neighbours_ok: bool = False

    @property
    def verdict(self) -> str:
        """usable: every hour the day needs is there. small_hours is a warning, not a failure,
        because strikes and engineering work also make an hour small."""
        if self.present == 0:
            return "missing"
        if self.missing_hours or self.broken_hours:
            return "gappy"
        if not self.neighbours_ok:
            return "edge_gap"
        return "check_size" if self.small_hours else "usable"


def day_type(day: date) -> str:
    return {5: "sat", 6: "sun"}.get(day.weekday(), "weekday")


def looks_intact(path: Path) -> bool:
    """Cheap: a gzip header and more than an empty body. The parser does the full read later."""
    if path.stat().st_size < MIN_BYTES:
        return False
    with path.open("rb") as fh:
        return fh.read(2) == GZIP_MAGIC


def find_files(roots: Iterable[Path], days: Iterable[date]) -> dict[tuple[date, int], Path]:
    """The first intact copy of each hour over `roots`; a broken copy only if there is no other."""
    out: dict[tuple[date, int], Path] = {}
    for d in days:
        for h in range(24):
            copies = [p for r in roots if (p := r / d.isoformat() / f"{h:02d}.pport.gz").exists()]
            if copies:
                out[(d, h)] = next((p for p in copies if looks_intact(p)), copies[0])
    return out


def reference_sizes(files: dict[tuple[date, int], Path]) -> dict[tuple[str, int], float]:
    groups: dict[tuple[str, int], list[int]] = {}
    for (d, h), p in files.items():
        if looks_intact(p):
            groups.setdefault((day_type(d), h), []).append(p.stat().st_size)
    return {k: statistics.median(v) for k, v in groups.items() if len(v) >= 3}


def judge(
    days: Iterable[date], files: dict[tuple[date, int], Path], ref: dict[tuple[str, int], float]
) -> list[DayQuality]:
    """`files` must also cover the day before and after each judged day."""
    good = {k for k, p in files.items() if looks_intact(p)}
    out = []
    for d in days:
        need = expected_labels(d)
        have = {h for h in need if (d, h) in files}
        q = DayQuality(d, len(need), len(have & {h for h in need if (d, h) in good}))
        q.missing_hours = sorted(need - have)
        q.broken_hours = sorted(h for h in have if (d, h) not in good)
        q.small_hours = [
            h
            for h in sorted(have)
            if h in DAY_HOURS
            and (d, h) in good
            and (usual := ref.get((day_type(d), h)))
            and files[(d, h)].stat().st_size < SMALL * usual
        ]
        q.neighbours_ok = is_complete(d, good)
        out.append(q)
    return out


def with_neighbours(days: Iterable[date]) -> list[date]:
    s = {d + timedelta(days=i) for d in days for i in (-1, 0, 1)}
    return sorted(s)

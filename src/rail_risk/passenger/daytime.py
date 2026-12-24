# ruff: noqa: E501, S608
"""Scoring a day whose neighbours are missing from the archive.

The archive cuts its hour files at UK midnight. A service date normally needs the evening before
(schedules are sent ahead) and the early hours after (late trains). Where those files are missing,
the day is built from its own 24 files alone and only daytime trains are scored: both trains of the
pair make their first and last public calls between 05:00 and 21:00 UK time. Everything else is the
ordinary pair builder, so a daytime row means the same as any other row.

scripts/passenger_rehearse_daytime.py measures what this costs on open days, where both ways work.
"""

import tempfile
from datetime import date, timedelta
from pathlib import Path

import duckdb
import pandas as pd

from rail_risk.baselines.split import expected_labels
from rail_risk.connections import build as B
from rail_risk.ingest import pport_extract as P

START_HOUR, END_HOUR = 5, 21  # UK time; an end at 21:00 leaves three hours for a late arrival
MESSAGES = ("schedules", "schedule_points", "associations", "stop_updates")


def own_files(root: Path, day: date, dest: Path) -> int:
    """A tree at `dest` holding only the messages from the day's own hour files, with the outcomes
    worked out again from those alone. Returns the number of hours that had any stop update."""
    shut = P.closed_days([day], P._ACTIVE_SPLIT)
    if shut:
        raise PermissionError(f"{day} is locked until the final test")
    hours = 0
    # a train of the night before still running is filed under its own service date
    for table, ssd in [*((t, day) for t in MESSAGES), ("stop_updates", day - timedelta(days=1))]:
        d = dest / table / f"service_date={ssd}"
        d.mkdir(parents=True)
        files = sorted((root / table / d.name).glob(f"{day}_*.parquet"))
        for f in files:
            (d / f.name).symlink_to(f.resolve())
        hours = max(hours, len(files))
    P.stop_actuals_for_day(dest, day)
    return hours


def daytime_trains(root: Path, day: date) -> set[str]:
    """Trains whose first and last public calls, in the first schedule seen, are in the window."""
    con = duckdb.connect()
    con.execute("SET TimeZone='UTC'")
    try:
        if not P.train_pool_view(
            con, root, "sp", "schedule_points", ["rid", "pt_arr", "pt_dep", "message_time"], [day]
        ):
            return set()
        local = "timezone('Europe/London', {})"
        got = con.execute(
            f"""
            WITH f AS (SELECT *, min(message_time) OVER (PARTITION BY rid) AS seen FROM sp),
            e AS (SELECT rid, min(least(pt_arr, pt_dep)) AS a, max(greatest(pt_arr, pt_dep)) AS z
                  FROM f WHERE message_time = seen GROUP BY rid)
            SELECT rid FROM e
            WHERE {local.format("a")} >= DATE '{day}' + INTERVAL {START_HOUR} HOUR
              AND {local.format("z")} <= DATE '{day}' + INTERVAL {END_HOUR} HOUR
            """
        ).fetchall()
    finally:
        con.close()
    return {r[0] for r in got}


def keep_daytime(df: pd.DataFrame, trains: set[str]) -> pd.DataFrame:
    if df.empty:
        return df
    return df[df["in_rid"].isin(trains) & df["out_rid"].isin(trains)].reset_index(drop=True)


def build_day(
    root: Path, day: date, cfg: dict, mct: pd.DataFrame, tiplocs: pd.DataFrame, thin: int
) -> pd.DataFrame:
    """Pair rows of one day from its own files, daytime trains only."""
    with tempfile.TemporaryDirectory() as tmp:
        own = Path(tmp)
        hours, need = own_files(root, day, own), len(expected_labels(day))
        if hours != need:
            raise ValueError(f"{day} has {hours} of its {need} hours, so it is not scored")
        df, _ = B.build_day(own, day, cfg, mct, tiplocs, thin)
        return keep_daytime(df, daytime_trains(own, day))

# ruff: noqa: E501
"""The chance of missing a change, worked out when somebody asks.

The model was trained on rows made by connections/build.py. This module makes the same columns for
a few pairs of trains at any minute from the board, using only messages stamped at or before that
minute, and applies the model with its calibration interpolated between the lead times it was
fitted at. scripts/passenger_break_it.py checks the columns against build.py on real pairs.
"""

import json
from bisect import bisect_right
from pathlib import Path

import joblib
import numpy as np
import pandas as pd

from rail_risk.connections import baseline as BL
from rail_risk.connections import models as M
from rail_risk.passenger.board import Board
from rail_risk.serving.guard import Guard

WINDOW_S = 12 * 3600  # an actual or forecast further than this from its plan is ignored
QUIET = (60, 240)
MISSING = float("nan")


class _Between(dict):
    """A value per fitted lead time, read in between by straight line."""

    def get(self, k, default=None):
        ks = sorted(self)
        return float(np.interp(k, ks, [self[i] for i in ks])) if ks else default


def rows(board: Board, pairs: list[dict], now: int) -> pd.DataFrame:
    """Model columns for pairs of {in_rid, out_rid, hub, tpl, mct_min}. A pair whose trains were
    not planned to meet at that place on the same service date in the first timetable is left out."""
    q = board.con.execute
    trains: dict[tuple, dict | None] = {}
    places: dict[tuple, dict] = {}

    def train(rid: str, tpl: str, side: str) -> dict | None:
        """side is arr or dep: a circular service calls at the same place twice."""
        if (rid, tpl, side) in trains:
            return trains[rid, tpl, side]
        f = q(
            f"SELECT arr, dep, day FROM firsts WHERE rid = ? AND tpl = ? AND seen <= ? "  # noqa: S608
            f"AND {side} IS NOT NULL",
            (rid, tpl, now),
        ).fetchone()
        if f is None:
            trains[rid, tpl, side] = None
            return None
        ev = q(
            "SELECT event, est, actual FROM events WHERE rid = ? AND tpl = ? AND t <= ? "
            "ORDER BY t DESC, rowid DESC",
            (rid, tpl, now),
        ).fetchall()

        def newest(event: str, field: str, plan: int | None) -> float:
            if plan is None:
                return MISSING
            for e in ev:
                v = e[field]
                if e["event"] == event and v is not None and abs(v - plan) <= WINDOW_S:
                    return float(v - plan)
            return MISSING

        last = q(
            "SELECT late, actual FROM reports WHERE rid = ? AND t <= ? "
            "ORDER BY actual DESC, t DESC, tpl DESC, event DESC LIMIT 1",
            (rid, now),
        ).fetchone()
        gone = q(
            "SELECT cancelled FROM calls WHERE rid = ? AND tpl = ? AND seen <= ? "
            "ORDER BY seen DESC, rowid DESC LIMIT 1",
            (rid, tpl, now),
        ).fetchone()
        trains[rid, tpl, side] = {
            "arr": f["arr"], "dep": f["dep"], "day": f["day"],
            "arr_act": newest("arr", "actual", f["arr"]), "arr_est": newest("arr", "est", f["arr"]),
            "dep_act": newest("dep", "actual", f["dep"]), "dep_est": newest("dep", "est", f["dep"]),
            "last_late": last["late"] if last else MISSING,
            "last_age": now - last["actual"] if last else MISSING,
            "cancelled": bool(gone and gone["cancelled"]),
        }  # fmt: skip
        return trains[rid, tpl, side]

    def place(tpl: str, day: int, dep: int) -> dict:
        if (tpl, day, dep) not in places:
            n, late = q(
                "SELECT count(*), avg(late) / 60.0 FROM arrivals WHERE tpl = ? AND day = ? "
                "AND actual > ? AND t <= ?",
                (tpl, day, now - 1800, now),
            ).fetchone()
            c = q(
                "SELECT count(*) FROM cancels WHERE tpl = ? AND day = ? AND t > ? AND t <= ?",
                (tpl, day, now - 3600, now),
            ).fetchone()[0]
            s = q(
                "SELECT count(*) FROM firsts WHERE tpl = ? AND day = ? AND seen <= ? "
                "AND coalesce(dep, arr) BETWEEN ? AND ?",
                (tpl, day, now, dep - 1800, dep + 1800),
            ).fetchone()[0]
            places[tpl, day, dep] = {
                "cong_recent_n": n, "cong_recent_late_min": MISSING if late is None else late,
                "cong_cancel_n": c, "cong_sched_n": s,
            }  # fmt: skip
        return places[tpl, day, dep]

    out = []
    for i, p in enumerate(pairs):
        a, z = train(p["in_rid"], p["tpl"], "arr"), train(p["out_rid"], p["tpl"], "dep")
        if not a or not z or a["day"] != z["day"]:
            continue
        gap = (z["dep"] - a["arr"]) / 60.0
        known = z["arr_act"] == z["arr_act"]
        out.append({
            "pair": i, "hub": p["hub"], "gap": gap, "mct_min": p["mct_min"],
            "slack_min": gap - p["mct_min"], "horizon_min": (z["dep"] - now) / 60.0,
            "plan_dep_out": z["dep"], "plan_arr_in": a["arr"],
            "in_through": a["dep"] is not None, "out_through": z["arr"] is not None,
            "in_arr_late_s": a["arr_act"], "in_fc_late_s": a["arr_est"],
            "in_last_late_s": a["last_late"], "in_last_age_s": a["last_age"],
            "in_cancel_known": a["cancelled"], "out_dep_late_s": z["dep_act"],
            "out_fc_late_s": z["dep_est"], "out_arr_late_s": z["arr_act"] if known else z["arr_est"],
            "out_arr_actual": known, "out_last_late_s": z["last_late"],
            "out_last_age_s": z["last_age"], "out_cancel_known": z["cancelled"],
            **place(p["tpl"], z["day"], z["dep"]),
        })  # fmt: skip
    df = pd.DataFrame(out)
    if len(df):
        df["plan_dep_out"] = pd.to_datetime(df["plan_dep_out"], unit="s", utc=True)
    return df


class Scorer:
    def __init__(self, path: Path, guard: Path):
        blob = joblib.load(path)
        self.run_id = path.stem
        self.model, self.bar, self.config = blob["model"], blob["bar"], blob["config"]
        self.guard = Guard.from_json(json.loads(guard.read_text()))
        self.hubs = tuple(self.config["hubs"])
        self.min_lead, self.max_lead = min(self.config["horizons"]), max(self.config["horizons"])
        self.max_gap = self.config["max_gap_min"]
        self.p_cancel, self.width = _Between(self.model.p_cancel), _Between(blob["width"])
        self.widths_file, self._widths = path.with_suffix("") / "widths.json", (0, {})
        self.iso = self.model.iso["lgbm"]
        self.fitted = sorted(self.iso)
        for b in (self.model.clf, *self.model.A.boosters.values(), *self.model.D.boosters.values()):
            b.params["num_threads"] = 1  # a handful of rows: threads only add waiting

    def station_widths(self) -> dict:
        """{day: {station: {lead: width}}}, reread when the daily upkeep has added a day."""
        f = self.widths_file
        changed = f.stat().st_mtime_ns if f.exists() else 0
        if changed != self._widths[0]:
            days = json.loads(f.read_text())
            read = {
                d: {hub: _Between({int(h): w for h, w in v.items()}) for hub, v in hubs.items()}
                for d, hubs in days.items()
            }
            self._widths = (changed, read)
        return self._widths[1]

    def range_width(self, df: pd.DataFrame) -> np.ndarray:
        """How far to stretch each arrival range: by the station's own last days when they were
        worked out for that day, else by the width found on train days."""
        known = self.station_widths()
        days = df["plan_dep_out"].dt.tz_convert("Europe/London").dt.strftime("%Y-%m-%d")
        return np.array([
            known.get(d, {}).get(hub, self.width).get(h)
            for d, hub, h in zip(days, df["hub"], df["horizon_min"], strict=True)
        ])  # fmt: skip

    def calibrated(self, raw: np.ndarray, lead: np.ndarray) -> np.ndarray:
        out = np.empty(len(raw))
        for i, (r, h) in enumerate(zip(raw, lead, strict=True)):
            k = bisect_right(self.fitted, h)
            lo, hi = self.fitted[max(k - 1, 0)], self.fitted[min(k, len(self.fitted) - 1)]
            a = self.iso[lo].predict([r])[0]
            b = a if hi == lo else self.iso[hi].predict([r])[0]
            w = 0.0 if hi == lo else (h - lo) / (hi - lo)
            out[i] = (1 - w) * a + w * b
        return out

    def predict(self, df: pd.DataFrame) -> pd.DataFrame:
        """p_model (chance of a miss) and the first train's 80% arrival range in minutes late."""
        x = M.prep(df)
        phys = M.physical_p(x, self.model.A, self.model.D, self.p_cancel)
        xb = x[M.FEATS_B].assign(p_phys=phys.astype("float32"))
        raw = self.model.clf.predict(xb, num_threads=1)
        q = self.model.A.raw(x)
        w = np.maximum(q[:, 5] - q[:, 1], M.EPS_WIDTH) * self.range_width(df)
        return df.assign(
            p_model=self.calibrated(raw, df["horizon_min"].to_numpy()),
            arr_lo=q[:, 1] - w, arr_mid=q[:, 3], arr_hi=q[:, 5] + w,
        )  # fmt: skip

    def score(self, board: Board, pairs: list[dict], now: int) -> list[dict | None]:
        """One answer per pair, in order; None where the model has nothing to say."""
        out: list[dict | None] = [None] * len(pairs)
        df = rows(board, pairs, now)
        if df.empty:
            return out
        ok = df["horizon_min"].between(self.min_lead, self.max_lead) & df["out_dep_late_s"].isna()
        ok &= df["gap"].between(df["mct_min"], self.max_gap)
        df = df[ok].reset_index(drop=True)
        if df.empty:
            return out
        df = self.predict(df)
        quiet = board.silence(now, QUIET)
        df["feed_age_min"] = quiet["age"]
        for w in QUIET:
            df[f"feed_gap{w}"] = quiet[w]
        df["p_b"], df["p_bar"] = df["p_model"], BL.predict(self.bar, df)
        g = self.guard.pairs(df)
        for r, p, stale in zip(df.to_dict("records"), g["p_final"], g["stale"], strict=True):
            out[r["pair"]] = {
                "p_miss": float(p), "stale": bool(stale), "arrived": r["in_arr_late_s"] == r["in_arr_late_s"],
                "arrival": [r["plan_arr_in"] + 60 * r[k] for k in ("arr_lo", "arr_mid", "arr_hi")],
            }  # fmt: skip
        return out

# ruff: noqa: E501
"""Keeping the change model honest after it ships: daily scores, alerts, promotion and rollback.

The served model is whatever reports/passenger/model.json names. Every promotion appends to
reports/passenger/served.json, and a rollback goes back one step in that list. The API rereads the
card when it changes, so neither needs a restart.

Days are read through the split, so a locked day (split=fresh_test) is refused here as well.
"""

import json
import os
import shutil
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import joblib
import numpy as np
import pandas as pd

from rail_risk.baselines.split import network_split
from rail_risk.connections import baseline as BL
from rail_risk.connections import data as DD
from rail_risk.connections import models as M
from rail_risk.evaluation import _bin_stats
from rail_risk.passenger.score import Scorer

MODELS = Path("data/interim/passenger/models")
PAIRS = Path("data/interim/passenger/pairs")
REPORTS = Path("reports/passenger")
GUARD = Path("reports/serving/guard_v2.json")
WIDTH_DAYS, WIDTH_ROWS = 7, 100  # a station range is set on this many days, given enough trains
RANGE80 = (0.70, 0.90)  # a single day's arrival range share outside this is worth a look
MAX_ECE = 0.05  # GOAL test 5
MIN_FREE_GB = 10
MAX_LOSS_PCT = 1.0  # GOAL test 6b


class Refused(RuntimeError):
    """The step is not allowed as things stand."""


def write_json(path: Path, value) -> None:
    """Whole or not at all: the API may read this file at any moment."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, indent=1, default=float) + "\n")
    os.replace(tmp, path)


def day_ci(diff: np.ndarray, day: np.ndarray, seed: int = 20261015) -> list[float]:
    """95% interval of a mean difference, resampling whole days."""
    g = pd.DataFrame({"d": diff, "day": day}).groupby("day")["d"].agg(["sum", "size"]).to_numpy()
    ix = np.random.default_rng(seed).integers(0, len(g), (2000, len(g)))
    m = g[ix, 0].sum(1) / g[ix, 1].sum(1)
    return [round(float(x), 5) for x in np.quantile(m, [0.025, 0.975])]


def outside(raw: np.ndarray, late: np.ndarray) -> np.ndarray:
    """How far outside its raw 80% range each arrival fell, in range widths."""
    lo, hi = raw[:, 1], raw[:, 5]
    return np.maximum(lo - late, late - hi) / np.maximum(hi - lo, M.EPS_WIDTH)


def range_misses(model, df: pd.DataFrame) -> pd.DataFrame:
    df = df[DD.not_arrived(df) & df["in_late_final_min"].notna()]
    s = outside(model.A.raw(M.prep(df)), df["in_late_final_min"].to_numpy())
    return pd.DataFrame({"hub": df["hub"], "lead": df["horizon_min"].astype(int), "s": s})


def widths_for(before: list[pd.DataFrame], fallback: dict) -> dict:
    """{station: {lead: width}} so that 80% of the arrivals of the days given fell inside."""
    out: dict = {}
    for (hub, lead), s in pd.concat(before).groupby(["hub", "lead"])["s"]:
        w = float(s.quantile(0.8)) if len(s) >= WIDTH_ROWS else fallback[lead]
        out.setdefault(hub, {})[str(lead)] = round(w, 5)
    return out


def refresh_widths(run_id: str) -> dict:
    """Station range widths for every validation day and the day after, each from the days before
    it alone. The first three days have too little behind them and keep the fitted width. Returns
    the share of arrivals inside the range on the days that had one."""
    blob = joblib.load(MODELS / f"{run_id}.joblib")
    days = list(network_split()[0].validation)
    done, out, kept = [], {}, []
    for d in [*days, days[-1] + timedelta(days=1)]:
        if len(done) >= 3:
            out[str(d)] = widths_for(done[-WIDTH_DAYS:], blob["width"])
        f = PAIRS / "validation" / f"service_date={d}" / "part.parquet"
        if d in days:
            x = range_misses(blob["model"], DD.labelled(pd.read_parquet(f)))
            done.append(x)
            if str(d) in out:
                w = [out[str(d)].get(k, {}).get(str(h)) for k, h in zip(x.hub, x.lead, strict=True)]
                w = pd.Series(w, x.index, dtype=float).fillna(x["lead"].map(blob["width"]))
                kept.append(
                    x.assign(inside=x["s"] <= w, new=x["hub"].isin(blob["config"]["held_hubs"]))
                )
    write_json(MODELS / run_id / "widths.json", out)
    k = pd.concat(kept)
    share = lambda g: {str(a): round(float(v), 3) for a, v in g["inside"].mean().items()}  # noqa: E731
    return {
        "first_day": min(out), "all": round(float(k.inside.mean()), 3),
        "by_lead": share(k.groupby("lead")), "by_station": share(k.groupby("hub")),
        "new_stations_by_lead": share(k[k.new].groupby("lead")),
    }  # fmt: skip


def day_rows(day: date, config: dict, block: str = "validation") -> pd.DataFrame:
    """Labelled pairs of one validation or used_check day, while the first train had not arrived, where both
    trains' service groups or the station were kept out of training."""
    if block == "validation" and day not in network_split()[0].validation:
        raise Refused(f"{day} is not a validation day, so it is not scored here.")
    f = PAIRS / block / f"service_date={day}" / "part.parquet"
    if not f.exists():
        raise Refused(f"No pairs for {day}: run scripts/passenger_build_pairs.py.")
    df = DD.labelled(DD.flag_groups(pd.read_parquet(f), config))
    new = (df["in_held"] & df["out_held"]) | df["hub"].isin(config["held_hubs"])
    return df[new & DD.not_arrived(df)].reset_index(drop=True)


def score_day(scorer: Scorer, day: date) -> dict:
    """One day's accuracy, with what is wrong with it in words."""
    df = scorer.predict(day_rows(day, scorer.config))
    y, p = df["miss"].to_numpy(float), df["p_model"].to_numpy()
    brier, ece, _ = _bin_stats(p, y, 10)
    simple = float(np.mean((BL.predict(scorer.bar, df) - y) ** 2))
    late = df["in_late_final_min"]
    hit = float(late.between(df["arr_lo"], df["arr_hi"])[late.notna()].mean())
    alerts = []
    if brier >= simple:
        alerts.append(f"no better than the simple rule (error {brier:.4f} against {simple:.4f})")
    if ece > MAX_ECE:
        alerts.append(f"chances are off by {ece:.3f} on average (limit {MAX_ECE})")
    if not RANGE80[0] <= hit <= RANGE80[1]:
        alerts.append(f"arrival ranges held {hit:.0%} of trains (expected about 80%)")
    return {
        "day": str(day), "run_id": scorer.run_id, "n": len(df),
        "said": round(float(1 - p.mean()), 4), "happened": round(float(1 - y.mean()), 4),
        "brier": round(brier, 5), "simple_brier": round(simple, 5), "ece": round(ece, 4),
        "range80": round(hit, 3), "alerts": alerts,
    }  # fmt: skip


def compare(new: Scorer, old: Scorer, days: list[date], block: str = "validation") -> dict:
    """The candidate against the served model on the same rows."""
    parts = []
    for d in days:
        df = day_rows(d, new.config, block)
        y = df["miss"].to_numpy(float)
        p, q = new.predict(df)["p_model"].to_numpy(), old.predict(df)["p_model"].to_numpy()
        parts.append(pd.DataFrame({"y": y, "p": p, "q": q, "day": str(d)}))
    x = pd.concat(parts, ignore_index=True)
    a, b = (x.p - x.y) ** 2, (x.q - x.y) ** 2
    return {
        "n": len(x), "new_brier": round(float(a.mean()), 5), "old_brier": round(float(b.mean()), 5),
        "difference_ci95": day_ci((a - b).to_numpy(), x.day.to_numpy()),
        "new_ece": round(_bin_stats(x.p.to_numpy(), x.y.to_numpy(), 10)[1], 4),
    }  # fmt: skip


def history() -> list[dict]:
    f = REPORTS / "served.json"
    return json.loads(f.read_text()) if f.exists() else []


def served() -> str | None:
    f = REPORTS / "model.json"
    return json.loads(f.read_text())["run_id"] if f.exists() else None


def put_live(run_id: str, why: str, check: dict | None = None) -> None:
    """Make the run the served one: its card and scorecard, then the line in the history."""
    d = MODELS / run_id
    for f in (MODELS / f"{run_id}.joblib", d / "model.json", d / "scorecard.json"):
        if not f.exists():
            raise Refused(f"{f} is missing, so {run_id} cannot be served.")
    past = history()
    for name in ("scorecard.json", "model.json"):  # the card last: it is what switches the site
        tmp = REPORTS / f"{name}.tmp"
        shutil.copyfile(d / name, tmp)
        os.replace(tmp, REPORTS / name)
    at = datetime.now(UTC).isoformat(timespec="seconds")
    write_json(
        REPORTS / "served.json", [*past, {"run_id": run_id, "at": at, "why": why, "check": check}]
    )


def check_days() -> list[date]:
    """The used days kept out of every fit, for comparing models."""
    files = sorted((PAIRS / "used_check").glob("service_date=*/part.parquet"))
    return [date.fromisoformat(f.parent.name.split("=")[1]) for f in files]


def promote(run_id: str) -> dict:
    """Serve the run only if it is clearly better than the one being served. A run fitted with used
    days is judged on the used days it did not see, and must not be clearly worse on validation."""
    now = served()
    if now == run_id:
        raise Refused("That run is already being served.")
    split, _ = network_split()
    new, old = (Scorer(MODELS / f"{r}.joblib", GUARD) for r in (run_id, now))
    c, where = compare(new, old, list(split.validation)), "validation days"
    if joblib.load(MODELS / f"{run_id}.joblib").get("used_days"):
        if not (days := check_days()):
            raise Refused("No used_check pairs: run scripts/passenger_build_pairs.py --used.")
        if c["difference_ci95"][0] > 0:
            raise Refused(f"Not promoted, it is worse on validation days: {json.dumps(c)}")
        c = {**compare(new, old, days, "used_check"), "validation": c}
        where = f"{days[0]} to {days[-1]}"
    if not (c["difference_ci95"][1] < 0 and c["new_ece"] <= MAX_ECE):
        raise Refused(f"Not promoted, it is not clearly better than {now}: {json.dumps(c)}")
    put_live(run_id, f"beat {now} on {where}", c)
    return c


def rollback() -> str:
    """Serve the run that was live before this one."""
    past, now = history(), served()
    before = [h["run_id"] for h in past if h["run_id"] != now]
    if not before:
        raise Refused("There is no earlier run to go back to.")
    put_live(before[-1], f"rolled back from {now}")
    return before[-1]


def check(
    site: str | None = None, reports: Path = REPORTS, loss: Path = Path("reports/capture_loss")
) -> list[str]:
    """Everything that needs a person, in words. Empty when all is well."""
    out = []
    run = served()
    if run is None or not (MODELS / f"{run}.joblib").exists():
        out.append("The served change model is missing.")
    free = shutil.disk_usage(".").free / 1e9
    if free < MIN_FREE_GB:
        out.append(f"Only {free:.0f} GB of disk space is left.")
    days = sorted((reports / "daily").glob("*.json"))
    if days:
        d = json.loads(days[-1].read_text())
        out += [f"{d['day']}: {a}" for a in d["alerts"]]
    lost = sorted(loss.glob("*.json"))
    if lost:
        d = json.loads(lost[-1].read_text())
        if (d.get("loss_pct") or 0) > MAX_LOSS_PCT:
            out.append(f"Darwin capture lost {d['loss_pct']:.0f}% of messages on {d['day_utc']}.")
    if site:
        import httpx

        try:
            s = httpx.get(f"{site}/api/status", timeout=10).raise_for_status().json()
            if s["model_runs"]["connection"] != run:
                out.append(
                    f"The site serves {s['model_runs']['connection'][:8]}, not {str(run)[:8]}."
                )
        except (httpx.HTTPError, ValueError, KeyError) as e:
            out.append(f"The site did not answer: {type(e).__name__}.")
    return out

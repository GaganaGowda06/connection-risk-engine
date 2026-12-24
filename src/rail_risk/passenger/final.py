# ruff: noqa: E501
"""The final test: both models the site shows, scored once on days nobody has looked at.

Used by scripts/passenger_final.py. The same functions run in the rehearsal on open days and in the
real run, so the real run executes nothing new. The real run needs reports/final_test/freeze.json,
which names the commit, the runs and a fingerprint of every file that decides an answer.

A day is `full` when its own files and its neighbours' are all intact, `daytime` when only its own
are (rail_risk.passenger.daytime), and is left out otherwise. Nothing is written about how the
models did until every day has been scored.
"""

import csv
import hashlib
import json
import subprocess
import tempfile
from datetime import date
from pathlib import Path

import joblib
import numpy as np
import pandas as pd

from rail_risk import data_quality as Q
from rail_risk.baselines import build as BB
from rail_risk.baselines import models as BM
from rail_risk.baselines.split import expected_labels, is_complete
from rail_risk.clean.run import route_specs
from rail_risk.config import load_routes
from rail_risk.connections import baseline as BL
from rail_risk.connections import build as B
from rail_risk.connections import data as DD
from rail_risk.evaluation import _bin_stats
from rail_risk.ingest import pport_extract as P
from rail_risk.network_model import adaptive as A
from rail_risk.network_model import calibrate as C
from rail_risk.network_model import dataset as ND
from rail_risk.network_model import features as F
from rail_risk.passenger import daytime as D
from rail_risk.passenger import upkeep as U
from rail_risk.passenger.score import Scorer
from rail_risk.serving import artifacts as AR
from rail_risk.serving.arrival import due_arrival

ROOTS = [Path("data/raw/darwin_archive"), Path("data/raw/darwin_backfill")]
DAYS_CSV = Path("reports/data_quality/days.csv")
CONFIG = Path("config/passenger.yaml")
TIPLOCS = Path("data/interim/ref/tiploc_crs.parquet")
REPORT = Path("reports/final_test")
TIMETABLE_CHANGE = "2026-12-13"
HEADLINE = "together"
LIMITS = {  # GOAL.md tests 2 to 5
    "coverage": [0.78, 0.82],
    "worst_route_coverage": 0.70,
    "max_ece": 0.05,
    "min_hubs": 2,
}
EVERYTHING = pd.Timedelta(days=2)


class NotReady(RuntimeError):
    """The final test cannot run as things stand."""


# ---------------------------------------------------------------- days and files


def planned_days(path: Path = DAYS_CSV) -> list[date]:
    """Days whose own files were all intact when the archive was checked."""
    with path.open() as fh:
        return [
            date.fromisoformat(r["day"])
            for r in csv.DictReader(fh)
            if r["verdict"] in ("usable", "check_size", "edge_gap")
        ]


def parse(days: list[date], roots: list[Path], out: Path, workers: int) -> set[tuple[date, int]]:
    """Parse every hour file in `roots` for the days and their neighbours. Returns the hours that
    were read to the end; a truncated one counts as missing."""
    if P.closed_days(days, "train_pool"):
        P.fresh_gate()  # not even parsed before the freeze
    files = Q.find_files(roots, Q.with_neighbours(days))
    good = set()
    for (d, h), st in zip(files, P.extract(list(files.values()), out, workers), strict=True):
        if st.status == "ok":
            good.add((d, h))
    return good


def kinds(days: list[date], good: set[tuple[date, int]]) -> dict[date, str]:
    out = {}
    for d in days:
        if all((d, h) in good for h in expected_labels(d)):
            out[d] = "full" if is_complete(d, good) else "daytime"
    return out


# ---------------------------------------------------------------- one day


def _changes(root: Path, day: date, kind: str, scorer: Scorer, network) -> pd.DataFrame:
    cfg, mct, tc = scorer.config, B.load_mct_table(), pd.read_parquet(TIPLOCS)
    thin = int(cfg["thin"]["validation"])
    if kind == "full":
        df, _ = B.build_day(root, day, cfg, mct, tc, thin)
    else:
        df = D.build_day(root, day, cfg, mct, tc, thin)
    if df.empty:
        raise NotReady(f"no pairs were built for {day}")
    df = DD.labelled(DD.flag_groups(df[df["out_dep_late_s"].isna()], cfg))
    df = df[DD.not_arrived(df)].reset_index(drop=True)
    df = scorer.predict(df)
    df["p_simple"] = BL.predict(scorer.bar, df)
    df["held_hub"] = df["hub"].isin(cfg["held_hubs"])
    df["outside"] = U.range_misses(scorer.model, df)["s"]
    df["p_network"] = np.nan
    m = df["hub"].isin(["BHM", "MAN", "BRI"]) & df["horizon_min"].isin([5, 15, 30, 60])
    if m.any():
        part = df[m].reset_index(drop=True)
        df.loc[m, "p_network"] = network.predict(part)["lgbm_cal"].to_numpy()
    df["day"] = str(day)
    return df[[
        "day", "hub", "in_rid", "out_rid", "horizon_min", "miss", "p_model", "p_simple",
        "p_network", "in_held", "out_held", "held_hub", "outside",
    ]].assign(kind=kind)  # fmt: skip


def _arrivals(root: Path, day: date, kind: str) -> pd.DataFrame:
    art, cal = AR.load(), C.Calibrated.load(AR.CAL_DIR / AR.ARRIVAL_RUN)
    routes = load_routes("config/routes.yaml")
    table = type(routes)(routes=[r for r in routes.routes if not r.legacy])
    specs = route_specs(table, pd.read_parquet(TIPLOCS))
    noon = pd.Timestamp(f"{day} 12:00", tz="UTC")
    fastest = pd.read_parquet(ND.FASTEST_COLD)
    span = (noon - EVERYTHING, noon + EVERYTHING)
    df = due_arrival(root, day, specs, *span, art, cal, fastest, F.bank_holidays())
    if df.empty:
        raise NotReady(f"no arrival forecasts were built for {day}")
    targets = BB.day_targets(root, day).rename(columns={"tpl": "dest_tpl", "actual": "actual_arr"})
    df = BB.pick_targets(df, targets)
    if kind == "daytime":
        df = df[df["rid"].isin(D.daytime_trains(root, day))]
    df = df[df["actual_arr"].notna()].reset_index(drop=True)
    df["target_min"] = (df["actual_arr"] - df["pt_arr"]).dt.total_seconds() / 60.0
    hist = BM.predict(art["hist_fit"], df)
    for name in ("persistence", "historical"):
        df[f"{name}_point"] = hist[name]["point"].to_numpy()
    df["historical_p"] = hist["historical"]["p_late"].to_numpy()
    df["held"] = df["route"].isin(art["held"])
    df["day"] = str(day)
    return df[[
        "day", "rid", "route", "horizon_min", "snap_time", "pt_arr", "target_min", "point",
        "raw_lo", "raw_hi", "p_late", "persistence_point", "historical_point", "historical_p", "held",
    ]].assign(kind=kind)  # fmt: skip


def score_day(job: tuple) -> str:
    """Both models on one day, saved under `out`. A day already there is not scored again."""
    root, day, kind, out, run_id, split = job
    dest = [out / name / f"{day}.parquet" for name in ("changes", "arrivals")]
    if all(f.exists() for f in dest):
        return f"{day} {kind} already there"
    B.MEMORY_LIMIT, B.THREADS = "3GB", 2
    scorer = Scorer(U.MODELS / f"{run_id}.joblib", U.GUARD)
    network = joblib.load(AR.MODELS5 / f"{AR.PMISS_RUN}.joblib")

    def work() -> None:
        changes = _changes(root, day, kind, scorer, network)
        if kind == "full":
            arrivals = _arrivals(root, day, kind)
        else:
            with tempfile.TemporaryDirectory() as tmp:
                D.own_files(root, day, Path(tmp))
                arrivals = _arrivals(Path(tmp), day, kind)
        for f, df in zip(dest, (changes, arrivals), strict=True):
            f.parent.mkdir(parents=True, exist_ok=True)
            df.to_parquet(f.with_suffix(".tmp"), index=False)
            f.with_suffix(".tmp").rename(f)

    if split == "fresh_test":
        with P.reading_split("fresh_test", "final_test"):
            work()
    else:
        work()
    return f"{day} {kind}"


# ---------------------------------------------------------------- the report


def add_change_ranges(df: pd.DataFrame, before: list[pd.DataFrame], width: dict) -> pd.DataFrame:
    """Whether each first train arrived inside its 80% range. The station widths of a day come only
    from the scored days before it, starting from `before` (the last validation days)."""
    past, parts = list(before), []
    for _, g in df.groupby("day"):
        seen = g[g["outside"].notna()]
        x = pd.DataFrame(
            {"hub": seen["hub"], "lead": seen["horizon_min"].astype(int), "s": seen["outside"]}
        )
        w = U.widths_for(past[-U.WIDTH_DAYS :], width)
        lim = [w.get(h, {}).get(str(k), width[k]) for h, k in zip(x["hub"], x["lead"], strict=True)]
        parts.append(g.assign(inside=(x["s"] <= np.array(lim)).astype(float)))
        past.append(x)
    return pd.concat(parts, ignore_index=True)


def add_arrival_ranges(df: pd.DataFrame, gs: A.GlobalScores, gamma: float) -> pd.DataFrame:
    """The adaptive 80% range, each route starting with no history, as in the earlier scorings."""
    df = df.reset_index(drop=True)
    r = A.run(df, gs, "aci_route", gamma)
    return df.assign(
        inside=df["target_min"].between(r["lo"], r["hi"]).astype(float), width=r["hi"] - r["lo"]
    )


def _gain(p: pd.Series, q: pd.Series, y: pd.Series, day: pd.Series) -> dict:
    d = ((p - y) ** 2 - (q - y) ** 2).to_numpy()
    return {"diff": round(float(d.mean()), 5), "ci95": U.day_ci(d, day.to_numpy())}


def change_cell(g: pd.DataFrame) -> dict:
    y = g["miss"].astype(float)
    brier, ece, _ = _bin_stats(g["p_model"].to_numpy(), y.to_numpy(), 10)
    inside = g["inside"].dropna()
    return {
        "n": len(g), "days": int(g["day"].nunique()), "miss_rate": round(float(y.mean()), 4),
        "brier": round(brier, 5), "ece": round(ece, 4),
        "simple_brier": round(float(((g["p_simple"] - y) ** 2).mean()), 5),
        "against_simple": _gain(g["p_model"], g["p_simple"], y, g["day"]),
        "range80": round(float(inside.mean()), 4) if len(inside) else None,
    }  # fmt: skip


def change_report(df: pd.DataFrame) -> dict:
    unseen = (df["in_held"] & df["out_held"]) | df["held_hub"]
    new = df[unseen]
    m = df["p_network"].notna()
    out = {
        "all": change_cell(df),
        "unseen": change_cell(new),
        "new_stations": change_cell(df[df["held_hub"]]),
        "unseen_by_hub": {k: change_cell(g) for k, g in new.groupby("hub")},
        "by_lead": {str(int(k)): change_cell(g) for k, g in df.groupby("horizon_min")},
    }
    if m.any():
        g = df[m]
        out["against_network_model"] = {
            "n": len(g), **_gain(g["p_model"], g["p_network"], g["miss"].astype(float), g["day"])
        }  # fmt: skip
    good = [
        k
        for k, c in out["unseen_by_hub"].items()
        if c["days"] > 1 and c["against_simple"]["ci95"][1] < 0 and c["ece"] <= LIMITS["max_ece"]
    ]
    out["goal_5"] = {
        "pass": len(good) >= LIMITS["min_hubs"] and out["unseen"]["ece"] <= LIMITS["max_ece"],
        "hubs_that_pass": good,
    }
    return out


def arrival_report(df: pd.DataFrame) -> dict:
    """GOAL tests 2 to 4, on routes the arrival model never trained on."""
    df = df[df["held"]]
    out: dict = {"rows": len(df), "routes": sorted(df["route"].unique()), "by_horizon": {}}
    ok2, ok4 = [], []
    for h, g in df.groupby("horizon_min"):
        y, day = g["target_min"], g["day"]
        err = {k: (g[c] - y).abs() for k, c in (("model", "point"), ("persistence", "persistence_point"), ("historical", "historical_point"))}  # fmt: skip
        ci = {k: U.day_ci((err["model"] - err[k]).to_numpy(), day.to_numpy()) for k in ("persistence", "historical")}  # fmt: skip
        late = (y >= 15).astype(float)
        brier, ece, _ = _bin_stats(g["p_late"].to_numpy(), late.to_numpy(), 10)
        gain = _gain(g["p_late"], g["historical_p"], late, day)
        out["by_horizon"][str(int(h))] = {
            "n": len(g), "mae": {k: round(float(v.mean()), 3) for k, v in err.items()},
            "mae_minus": ci, "late15_rate": round(float(late.mean()), 4),
            "late15_brier": round(brier, 5), "late15_ece": round(ece, 4),
            "late15_against_historical": gain, "coverage": round(float(g["inside"].mean()), 4),
        }  # fmt: skip
        ok2.append(all(c[1] < 0 for c in ci.values()))
        ok4.append(gain["ci95"][1] < 0 and ece <= LIMITS["max_ece"])
    route = df.groupby("route")["inside"].mean()
    cover, (lo, hi) = float(df["inside"].mean()), LIMITS["coverage"]
    out["coverage"] = round(cover, 4)
    out["coverage_by_route"] = {k: round(float(v), 4) for k, v in route.items()}
    out["mean_width_min"] = round(float(df["width"].mean()), 2)
    both = set(df["horizon_min"].astype(int)) >= {15, 60}
    out["goal_2"] = {"pass": both and all(ok2)}
    out["goal_3"] = {
        "pass": lo <= cover <= hi and bool(route.min() >= LIMITS["worst_route_coverage"])
    }
    out["goal_4"] = {"pass": both and all(ok4)}
    return out


def report(out: Path, days: list[date], run_id: str, before: list[pd.DataFrame]) -> dict:
    """Every group of days, from the saved answers. `days` must all have been scored."""
    read = lambda name: pd.concat(  # noqa: E731
        [pd.read_parquet(out / name / f"{d}.parquet") for d in sorted(days)], ignore_index=True
    )
    art, blob = AR.load(), joblib.load(U.MODELS / f"{run_id}.joblib")
    c = add_change_ranges(read("changes"), before, blob["width"])
    a = add_arrival_ranges(read("arrivals"), art["gs"], art["gamma"])
    groups = {
        "together": lambda x: x["day"] > "",
        "full": lambda x: x["kind"] == "full",
        "daytime": lambda x: x["kind"] == "daytime",
        "before_timetable_change": lambda x: x["day"] < TIMETABLE_CHANGE,
        "after_timetable_change": lambda x: x["day"] >= TIMETABLE_CHANGE,
    }
    res = {}
    for name, pick in groups.items():
        cg, ag = c[pick(c)], a[pick(a)]
        if len(cg) and len(ag):
            res[name] = {
                "days": sorted(cg["day"].unique()),
                "changes": change_report(cg),
                "arrivals": arrival_report(ag),
            }
    head = res[HEADLINE]
    goals = {k: head["arrivals"][k]["pass"] for k in ("goal_2", "goal_3", "goal_4")}
    goals["goal_5"] = head["changes"]["goal_5"]["pass"]
    return {"headline": HEADLINE, "goals": goals, "groups": res}


def validation_history(first: date, run_id: str) -> list[pd.DataFrame]:
    """Range misses of the last validation days before `first`, to start the station widths."""
    model = joblib.load(U.MODELS / f"{run_id}.joblib")["model"]
    files = {
        date.fromisoformat(f.parent.name.split("=")[1]): f
        for f in (U.PAIRS / "validation").glob("*/part.parquet")
    }
    days = sorted(d for d in files if d < first)[-U.WIDTH_DAYS :]
    return [U.range_misses(model, DD.labelled(pd.read_parquet(files[d]))) for d in days]


# ---------------------------------------------------------------- the freeze


def frozen_files(run_id: str) -> list[Path]:
    """Every file outside git that decides an answer, and the settings that do."""
    cal = AR.CAL_DIR / AR.ARRIVAL_RUN
    return [
        U.MODELS / f"{run_id}.joblib",
        *sorted(f for f in cal.rglob("*") if f.is_file() and f.name != "test_adaptive_predictions.parquet"),
        AR.ARTIFACTS, AR.MODELS5 / f"{AR.PMISS_RUN}.joblib", ND.FASTEST_COLD, TIPLOCS,
        Path("data/ref/mct.csv"), U.GUARD, CONFIG, DAYS_CSV, Path("config/routes.yaml"),
        Path("config/bank_holidays.json"), Path("config/stage1.yaml"),
        *sorted((U.PAIRS / "validation").glob("*/part.parquet"))[-U.WIDTH_DAYS:],
    ]  # fmt: skip


def fingerprint(files: list[Path]) -> dict[str, str]:
    return {str(f): hashlib.sha256(f.read_bytes()).hexdigest() for f in files}


def _git(*args: str) -> str:
    return subprocess.run(  # noqa: S603
        ["/usr/bin/env", "git", *args], capture_output=True, text=True, check=True
    ).stdout.strip()


def changed_since(commit: str) -> list[str]:
    """Files that differ from the commit, or are new, outside the final test's own reports."""
    names = _git("diff", "--name-only", commit).splitlines()
    names += _git("ls-files", "--others", "--exclude-standard").splitlines()
    return sorted(n for n in names if not n.startswith(f"{REPORT}/"))


def make_freeze(run_id: str) -> dict:
    head = _git("rev-parse", "HEAD")
    if other := changed_since(head):
        raise NotReady(f"commit these first: {', '.join(other[:5])}")
    return {
        "commit": head, "arrival_run": AR.ARRIVAL_RUN, "calibration_run": AR.CALIBRATION_RUN,
        "pmiss_run": run_id, "network_pmiss_run": AR.PMISS_RUN,
        "artifacts_sha256": fingerprint(frozen_files(run_id)), "limits": LIMITS,
        "headline": HEADLINE, "timetable_change": TIMETABLE_CHANGE,
        "days": [str(d) for d in planned_days()],
        "daytime_window_uk": [D.START_HOUR, D.END_HOUR],
    }  # fmt: skip


def check_freeze(path: Path) -> dict:
    """The freeze file, if everything it names is still exactly as it was."""
    if not path.exists():
        raise NotReady(f"there is no {path}")
    f = json.loads(path.read_text())
    wrong = []
    if other := changed_since(f["commit"]):
        wrong.append(f"changed since the freeze: {', '.join(other[:5])}")
    for name, sha in f["artifacts_sha256"].items():
        p = Path(name)
        if not p.exists() or hashlib.sha256(p.read_bytes()).hexdigest() != sha:
            wrong.append(f"{name} is not the frozen file")
    if (AR.ARRIVAL_RUN, AR.CALIBRATION_RUN) != (f["arrival_run"], f["calibration_run"]):
        wrong.append("the arrival runs differ")
    if (f["limits"], f["headline"]) != (LIMITS, HEADLINE):
        wrong.append("the limits or the headline group differ")
    if f["days"] != [str(d) for d in planned_days()]:
        wrong.append("the list of days differs")
    if wrong:
        raise NotReady("; ".join(wrong))
    return f

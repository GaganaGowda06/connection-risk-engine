#!/usr/bin/env python3
"""Fit the passenger change model (config/passenger.yaml) and compare it with the frozen one.

    uv run python scripts/passenger_fit.py [--used]

Fitted and calibrated on train days alone, without the held-out service groups and stations. Every
number here is on validation days: all of them, then pairs where both trains' service groups were
held out, then the held-out stations. --used adds the used_train days (the final test has used them)
to the fit; promotion then compares the models on the used_check days. Logged to MLflow
(experiment passenger_change).
Nothing is served until scripts/passenger_upkeep.py promotes the run.
"""

import argparse
import json
from pathlib import Path

import joblib
import mlflow
import numpy as np
import pandas as pd

from rail_risk.connections import baseline as BL
from rail_risk.connections import build as B
from rail_risk.connections import data as DD
from rail_risk.connections import pipeline as P
from rail_risk.evaluation import _bin_stats
from rail_risk.network_model.run import git_state
from rail_risk.passenger import upkeep as U
from rail_risk.serving import artifacts as AR

CONFIG = Path("config/passenger.yaml")
PAIRS = Path("data/interim/passenger/pairs")


def load(block: str, cfg: dict) -> pd.DataFrame:
    parts = [pd.read_parquet(f) for f in sorted((PAIRS / block).glob("*/part.parquet"))]
    df = pd.concat([p for p in parts if len(p)], ignore_index=True)
    df["ssd"] = df["ssd"].astype(str)
    df = DD.labelled(DD.flag_groups(df, cfg))
    df["held_hub"] = df["hub"].isin(cfg["held_hubs"])
    return df


def cell(df: pd.DataFrame, p: np.ndarray, bar: np.ndarray) -> dict:
    y = df["miss"].to_numpy(float)
    b, e, _ = _bin_stats(p, y, 10)
    gain = (p - y) ** 2 - (bar - y) ** 2
    return {
        "n": len(df),
        "miss_rate": round(float(y.mean()), 4),
        "brier": round(b, 5),
        "ece": round(e, 4),
        "bar_brier": round(float(np.mean((bar - y) ** 2)), 5),
        "minus_bar_ci95": U.day_ci(gain, df["ssd"].to_numpy()),
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--used", action="store_true")
    used = ap.parse_args().used
    head, dirty = git_state()
    cfg = B.load_config(CONFIG)
    tr, va = load("train", cfg), load("validation", cfg)
    if used:
        tr = pd.concat([tr, load("used_train", cfg)], ignore_index=True)
        if tr["ssd"].max() > "2026-12-07":
            raise RuntimeError("a check day reached the fit")
    used_days = sorted(d for d in tr["ssd"].unique() if d >= "2026-10-26")
    seen = lambda d: d[~d.held_group & ~d.held_hub].reset_index(drop=True)  # noqa: E731
    tr_ok = seen(tr)
    print("rows", len(tr_ok), len(va), flush=True)
    grid = [{"num_leaves": 63, "min_data_in_leaf": 200}]
    model = P.fit_all(tr_ok, None, log=lambda s: print(s, flush=True), grid=grid)
    bar = BL.fit(tr_ok)
    new = va.reset_index(drop=True)
    p = model.predict(new)["lgbm_cal"].to_numpy()
    q = BL.predict(bar, new)
    nya = DD.not_arrived(new).to_numpy()

    def cells(mask: np.ndarray, by: str) -> dict:
        d = new[mask & nya]
        return {str(k): cell(d.loc[ix], p[ix], q[ix]) for k, ix in d.groupby(by).groups.items()}

    strange = new.held_hub.to_numpy()
    fresh = (new.in_held & new.out_held).to_numpy() & ~strange
    res = {
        "all": cells(np.ones(len(new), bool), "horizon_min"),
        "both_trains_new_known_stations": cells(fresh, "horizon_min"),
        "new_stations": cells(strange, "horizon_min"),
        "by_station": cells(np.ones(len(new), bool), "hub"),
    }
    # the frozen model at the times and stations it covers, on the same rows
    old = joblib.load(AR.MODELS5 / f"{AR.PMISS_RUN}.joblib")
    m = fresh & new.hub.isin(["BHM", "MAN", "BRI"]).to_numpy()
    m &= new.horizon_min.isin([5, 15, 30, 60]).to_numpy()
    d = new[m].reset_index(drop=True)
    y, po = d["miss"].to_numpy(float), old.predict(d)["lgbm_cal"].to_numpy()
    diff = (p[m] - y) ** 2 - (po - y) ** 2
    res["against_frozen_model"] = {
        "n": len(d),
        "new_brier": round(float(np.mean((p[m] - y) ** 2)), 5),
        "frozen_brier": round(float(np.mean((po - y) ** 2)), 5),
        "difference_ci95": U.day_ci(diff, d["ssd"].to_numpy()),
    }

    # how far to stretch the first train's 80% arrival range at each lead time, set on train rows
    # scored by folds that never saw their service group; stations then follow their own last days
    ok = (DD.not_arrived(tr_ok) & tr_ok["in_late_final_min"].notna()).to_numpy()
    r = model.meta.pop("oof_a")[ok]
    s = U.outside(r, tr_ok.loc[ok, "in_late_final_min"].to_numpy())
    h = tr_ok.loc[ok, "horizon_min"].to_numpy()
    width = {int(k): float(np.quantile(s[h == k], 0.8)) for k in cfg["horizons"]}
    mlflow.set_tracking_uri(f"sqlite:///{Path('mlruns/mlflow.db').resolve()}")
    name = "passenger_change"
    if mlflow.get_experiment_by_name(name) is None:
        mlflow.create_experiment(name, artifact_location=str(Path("mlruns/artifacts").resolve()))
    mlflow.set_experiment(name)
    with mlflow.start_run(run_name=f"passenger-{head}") as run:
        mlflow.set_tags({"git_head": head, "git_dirty": str(dirty), "test_scored": "False"})
        mlflow.log_params({"train_rows": len(tr_ok), "validation_rows": len(va)})
        mlflow.log_param("used_days", len(used_days))
        mlflow.log_param("hubs", ",".join(cfg["hubs"]))
        mlflow.log_param("held_hubs", ",".join(cfg["held_hubs"]))
        for k in ("new_brier", "frozen_brier"):
            mlflow.log_metric(k, res["against_frozen_model"][k])
        run_id = run.info.run_id
    joblib.dump(
        {"model": model, "bar": bar, "config": cfg, "width": width, "used_days": used_days},
        U.MODELS / f"{run_id}.joblib",
        compress=3,
    )
    new.assign(p_miss=p, p_bar=q)[
        [
            "ssd",
            "hub",
            "horizon_min",
            "miss",
            "p_miss",
            "p_bar",
            "held_hub",
            "in_held",
            "out_held",
            "in_arr_late_s",
        ]
    ].to_parquet(U.MODELS / f"{run_id}_validation.parquet", index=False)
    ranges = U.refresh_widths(run_id)
    out = {
        "run_id": run_id,
        "git_head": head,
        "git_dirty": dirty,
        "used_days": used_days,
        **res,
        "arrival_range80": ranges,
    }
    U.write_json(U.MODELS / run_id / "model.json", out)
    print(json.dumps(out, indent=1, default=float))


if __name__ == "__main__":
    main()

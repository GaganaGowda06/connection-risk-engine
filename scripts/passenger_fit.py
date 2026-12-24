#!/usr/bin/env python3
"""Fit the passenger change model (config/passenger.yaml) and compare it with the frozen one.

    uv run python scripts/passenger_fit.py

Reads train and validation days only. Fitting and calibration never see the held-out service
groups or the held-out stations, so every number reported here is on trains, and for the held
stations places, that the model never saw. Logged to MLflow (experiment passenger_change).
"""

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
from rail_risk.serving import artifacts as AR

CONFIG = Path("config/passenger.yaml")
PAIRS = Path("data/interim/passenger/pairs")
OUT = Path("reports/passenger/model.json")
MODELS = Path("data/interim/passenger/models")


def load(block: str, cfg: dict) -> pd.DataFrame:
    parts = [pd.read_parquet(f) for f in sorted((PAIRS / block).glob("*/part.parquet"))]
    df = pd.concat([p for p in parts if len(p)], ignore_index=True)
    df["ssd"] = df["ssd"].astype(str)
    df = DD.labelled(DD.flag_groups(df, cfg))
    df["held_hub"] = df["hub"].isin(cfg["held_hubs"])
    return df


def day_ci(diff: np.ndarray, day: np.ndarray, seed: int = 20261015) -> list[float]:
    """95% interval of a mean difference, resampling whole days."""
    g = pd.DataFrame({"d": diff, "day": day}).groupby("day")["d"].agg(["sum", "size"]).to_numpy()
    ix = np.random.default_rng(seed).integers(0, len(g), (2000, len(g)))
    m = g[ix, 0].sum(1) / g[ix, 1].sum(1)
    return [round(float(x), 5) for x in np.quantile(m, [0.025, 0.975])]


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
        "minus_bar_ci95": day_ci(gain, df["ssd"].to_numpy()),
    }


def main() -> None:
    head, dirty = git_state()
    cfg = B.load_config(CONFIG)
    tr, va = load("train", cfg), load("validation", cfg)
    seen = lambda d: d[~d.held_group & ~d.held_hub].reset_index(drop=True)  # noqa: E731
    tr_ok, va_ok = seen(tr), seen(va)
    print("rows", len(tr_ok), len(va_ok), flush=True)
    grid = [{"num_leaves": 63, "min_data_in_leaf": 200}]
    model = P.fit_all(tr_ok, va_ok, log=lambda s: print(s, flush=True), grid=grid)
    bar = BL.fit(tr_ok)
    new = va[va.held_group | va.held_hub].reset_index(drop=True)
    p = model.predict(new)["lgbm_cal"].to_numpy()
    q = BL.predict(bar, new)
    nya = DD.not_arrived(new).to_numpy()

    def cells(mask: np.ndarray, by: str) -> dict:
        d = new[mask]
        return {str(k): cell(d.loc[ix], p[ix], q[ix]) for k, ix in d.groupby(by).groups.items()}

    known, strange = ~new.held_hub.to_numpy(), new.held_hub.to_numpy()
    res = {
        "unseen_services_at_known_stations": cells(known & nya, "horizon_min"),
        "unseen_stations": cells(strange & nya, "horizon_min"),
        "by_station": cells(nya, "hub"),
    }
    # the frozen model at the times and stations it covers, on the same rows
    old = joblib.load(AR.MODELS5 / f"{AR.PMISS_RUN}.joblib")
    m = known & new.hub.isin(["BHM", "MAN", "BRI"]).to_numpy()
    m &= new.horizon_min.isin([5, 15, 30, 60]).to_numpy()
    d = new[m].reset_index(drop=True)
    y, po = d["miss"].to_numpy(float), old.predict(d)["lgbm_cal"].to_numpy()
    diff = (p[m] - y) ** 2 - (po - y) ** 2
    res["against_frozen_model"] = {
        "n": len(d),
        "new_brier": round(float(np.mean((p[m] - y) ** 2)), 5),
        "frozen_brier": round(float(np.mean((po - y) ** 2)), 5),
        "difference_ci95": day_ci(diff, d["ssd"].to_numpy()),
    }

    # the first train's 80% arrival range: one width per lead time, set on the seen groups'
    # validation days, measured on the unseen ones
    def misses(d: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
        """How far outside the raw range each arrival fell, in range widths; and its lead time."""
        d = d[DD.not_arrived(d) & d["in_late_final_min"].notna()]
        r = model.A.raw(P.M.prep(d))
        a, w = d["in_late_final_min"].to_numpy(), np.maximum(r[:, 5] - r[:, 1], P.M.EPS_WIDTH)
        return np.maximum(r[:, 1] - a, a - r[:, 5]) / w, d["horizon_min"].to_numpy()

    s_ok, h_ok = misses(va_ok)
    s_new, h_new = misses(new)
    width = {int(h): float(np.quantile(s_ok[h_ok == h], 0.8)) for h in cfg["horizons"]}
    res["arrival_range80"] = {
        str(h): round(float((s_new[h_new == h] <= width[h]).mean()), 3) for h in cfg["horizons"]
    }
    mlflow.set_tracking_uri(f"sqlite:///{Path('mlruns/mlflow.db').resolve()}")
    name = "passenger_change"
    if mlflow.get_experiment_by_name(name) is None:
        mlflow.create_experiment(name, artifact_location=str(Path("mlruns/artifacts").resolve()))
    mlflow.set_experiment(name)
    with mlflow.start_run(run_name=f"passenger-{head}") as run:
        mlflow.set_tags({"git_head": head, "git_dirty": str(dirty), "test_scored": "False"})
        mlflow.log_params({"train_rows": len(tr_ok), "validation_rows": len(va_ok)})
        mlflow.log_param("hubs", ",".join(cfg["hubs"]))
        mlflow.log_param("held_hubs", ",".join(cfg["held_hubs"]))
        for k in ("new_brier", "frozen_brier"):
            mlflow.log_metric(k, res["against_frozen_model"][k])
        run_id = run.info.run_id
    MODELS.mkdir(parents=True, exist_ok=True)
    joblib.dump(
        {"model": model, "bar": bar, "config": cfg, "width": width}, MODELS / f"{run_id}.joblib"
    )
    new.assign(p_miss=p, p_bar=q)[
        ["ssd", "hub", "horizon_min", "miss", "p_miss", "p_bar", "held_hub", "in_arr_late_s"]
    ].to_parquet(MODELS / f"{run_id}_validation.parquet", index=False)
    out = {"run_id": run_id, "git_head": head, "git_dirty": dirty, **res}
    OUT.write_text(json.dumps(out, indent=1, default=float) + "\n")
    print(json.dumps(out, indent=1, default=float))


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
# ruff: noqa: E501
"""The public scorecard: what the site's model said on validation days against what happened.

    uv run python scripts/passenger_scorecard.py RUN

Every validation day (none was used to fit or calibrate), with the pairs whose trains or station
were kept out of training shown apart, and only while the first train had not arrived
(once it has, the answer is nearly certain and would flatter the score). Writes
scorecard.json beside the run's model card; promoting the run publishes both.
"""

import argparse
import json

import numpy as np
import pandas as pd

from rail_risk.passenger import upkeep as U

BANDS = [0.0, 0.4, 0.7, 0.9, 1.0]  # the four settings of the signal
LEADS = [15, 30, 60, 120, 240]


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("run")
    run = ap.parse_args().run
    df = pd.read_parquet(U.MODELS / f"{run}_validation.parquet")
    df = df[df["in_arr_late_s"].isna() & df["horizon_min"].isin(LEADS)]
    df = df.assign(said=1 - df["p_miss"], made=1 - df["miss"], simple=1 - df["p_bar"])

    def line(g: pd.DataFrame) -> dict:
        return {
            "n": len(g),
            "said": round(float(g["said"].mean()), 3),
            "happened": round(float(g["made"].mean()), 3),
        }

    def error(g: pd.DataFrame, col: str) -> float:
        return round(float(np.mean((g[col] - g["made"]) ** 2)), 4)

    band = np.clip(
        np.digitize(np.floor(df["said"] * 100 + 0.5) / 100, BANDS[1:-1]), 0, len(BANDS) - 2
    )
    out = {
        "run_id": run,
        "first_day": df["ssd"].min(),
        "last_day": df["ssd"].max(),
        **line(df),
        "bands": [
            {"from": BANDS[k], "to": BANDS[k + 1], **line(g)} for k, g in df.groupby(band)
        ],
        "groups": [
            {"name": n, **line(g), "error": error(g, "said"), "simple_error": error(g, "simple")}
            for n, g in (
                ("all", df),
                ("new_trains", df[df["in_held"] & df["out_held"] & ~df["held_hub"]]),
                ("new_stations", df[df["held_hub"]]),
            )
        ],
        "leads": [
            {"minutes": int(h), **line(g), "error": error(g, "said"), "simple_error": error(g, "simple")}
            for h, g in df.groupby("horizon_min")
        ],
        "stations": [
            {"crs": h, "trained_on": not bool(g["held_hub"].iloc[0]), **line(g)}
            for h, g in df.groupby("hub")
        ],
        "days": [{"day": d, **line(g)} for d, g in df.groupby("ssd")],
    }  # fmt: skip
    U.write_json(U.MODELS / run / "scorecard.json", out)
    print(
        json.dumps(
            {k: out[k] for k in ("run_id", "n", "said", "happened", "bands", "leads")}, indent=1
        )
    )


if __name__ == "__main__":
    main()

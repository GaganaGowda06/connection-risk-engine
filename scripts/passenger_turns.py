#!/usr/bin/env python3
# ruff: noqa: E501
"""How often a late previous trip makes the next one late (rail_risk.passenger.turns).

uv run python scripts/passenger_turns.py        # about 100 s, writes reports/passenger/turns.json

Fitted on every train day and checked on the validation days, which are written beside it.
"""

import json
from concurrent.futures import ProcessPoolExecutor
from datetime import date
from pathlib import Path

import numpy as np

from rail_risk.baselines.split import network_split
from rail_risk.passenger import turns as U
from rail_risk.passenger.upkeep import write_json

ROOT = Path("data/interim/pport")


def one(day: date) -> dict:
    return U.looks(ROOT, day).fetchnumpy()


def join(parts: list[dict]) -> dict:
    out = {}
    for k in parts[0]:
        if k != "z":
            out[k] = np.concatenate([np.ma.filled(np.ma.asarray(p[k], dtype=float), np.nan) for p in parts])  # fmt: skip
    return out


def main() -> None:
    split, _ = network_split()
    fit, check = list(split.train), list(split.validation)
    with ProcessPoolExecutor(4) as ex:
        got = list(ex.map(one, [*fit, *check]))
    cells = U.fit(join(got[: len(fit)]))
    val = join(got[len(fit) :])
    ok = (val["told"] < U.QUIET_MIN) & (val["gone"] == 0)
    said = {(c["lead"], c["short"]): c for c in cells}
    lead, short = U._bin(U.LEADS, val["lead"]), U._bin(U.SHORTS, val["short"])
    late, off = val["left_late"] >= 5, val["cancelled"] == 1
    checked = {"days": [str(check[0]), str(check[-1])], "at": {}}
    for m in U.ASK_AT:
        at = val["lead"] == m
        warned = at & ok & (short > 0)
        p = np.array([said[U.LEADS[i], U.SHORTS[j]]["late_5"] for i, j in zip(lead[warned], short[warned], strict=True)])  # fmt: skip
        checked["at"][m] = {
            "warned": int(warned.sum()), "said_late_5": round(float(p.mean()), 3),
            "left_5_late": round(float(late[warned].mean()), 3), "cancelled": round(float(off[warned].mean()), 3),
            "others_left_5_late": round(float(late[at & ok & (short == 0)].mean()), 3),
            "others_cancelled": round(float(off[at & ok & (short == 0)].mean()), 3),
            "late_starts_warned": round(float((late & warned).sum() / (late & at).sum()), 3),
            "late_starts_the_feed_had": round(float((late & at & (val["told"] >= U.QUIET_MIN)).sum() / (late & at).sum()), 3),
        }  # fmt: skip
    write_json(U.TURNS, {"levels": U.LEVELS, "days": [str(fit[0]), str(fit[-1])], "checked": checked, "cells": cells})  # fmt: skip
    print(json.dumps(checked, indent=1))
    for c in cells:
        print(c)


if __name__ == "__main__":
    main()

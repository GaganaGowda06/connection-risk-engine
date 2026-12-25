# ruff: noqa: E501
"""Daily scores, alerts, promotion and rollback of the served change model."""

import json
from datetime import date

import numpy as np
import pandas as pd
import pytest

from rail_risk.passenger import upkeep as U


@pytest.fixture
def shop(tmp_path, monkeypatch):
    """Two finished runs, the first one served."""
    monkeypatch.setattr(U, "MODELS", tmp_path / "models")
    monkeypatch.setattr(U, "REPORTS", tmp_path / "reports")
    for run in ("old", "new"):
        d = tmp_path / "models" / run
        d.mkdir(parents=True)
        (tmp_path / "models" / f"{run}.joblib").write_bytes(b"x")
        for f in ("model", "scorecard"):
            (d / f"{f}.json").write_text(json.dumps({"run_id": run}))
    (tmp_path / "reports").mkdir()
    U.put_live("old", "first")
    return tmp_path


def live(shop) -> tuple[str, str]:
    r = shop / "reports"
    return tuple(
        json.loads((r / f"{f}.json").read_text())["run_id"] for f in ("model", "scorecard")
    )


@pytest.fixture
def compared(monkeypatch):
    def set_to(ci, ece=0.01):
        monkeypatch.setattr(U, "Scorer", lambda *a: None)
        monkeypatch.setattr(U, "compare", lambda *a: {"difference_ci95": ci, "new_ece": ece})
        monkeypatch.setattr(U.joblib, "load", lambda f: {})

    return set_to


def test_a_better_run_goes_live_with_its_scorecard_and_one_step_back_undoes_it(shop, compared):
    compared([-0.002, -0.001])
    U.promote("new")
    assert live(shop) == ("new", "new")
    assert U.rollback() == "old"
    assert live(shop) == ("old", "old")
    assert [h["run_id"] for h in U.history()] == ["old", "new", "old"]


@pytest.mark.parametrize("ci,ece", [([-0.001, 0.0001], 0.01), ([-0.002, -0.001], 0.06)])
def test_a_run_that_is_not_clearly_better_or_is_badly_calibrated_stays_out(shop, compared, ci, ece):
    compared(ci, ece)
    with pytest.raises(U.Refused, match="Not promoted"):
        U.promote("new")
    assert live(shop) == ("old", "old")


@pytest.mark.parametrize(
    "check_ci,validation_ci,days,ok",
    [
        ([-0.002, -0.001], [-0.001, 0.001], 1, True),
        ([-0.002, 0.001], [-0.002, -0.001], 1, False),  # validation alone is not enough
        ([-0.002, -0.001], [0.001, 0.002], 1, False),
        ([-0.002, -0.001], [-0.002, -0.001], 0, False),
    ],
)
def test_a_run_fitted_on_used_days_is_judged_on_the_ones_it_did_not_see(
    shop, monkeypatch, check_ci, validation_ci, days, ok
):
    def compare(new, old, ds, block="validation"):
        return {
            "difference_ci95": check_ci if block == "used_check" else validation_ci,
            "new_ece": 0.01,
        }

    monkeypatch.setattr(U, "Scorer", lambda *a: None)
    monkeypatch.setattr(U, "compare", compare)
    monkeypatch.setattr(U.joblib, "load", lambda f: {"used_days": ["2026-10-26"]})
    monkeypatch.setattr(U, "check_days", lambda: [date(2026, 12, 8)] * days)
    if ok:
        U.promote("new")
        assert "2026-12-08" in U.history()[-1]["why"]
    else:
        with pytest.raises(U.Refused):
            U.promote("new")
    assert live(shop)[0] == ("new" if ok else "old")


def test_an_unfinished_run_and_an_empty_history_are_refused(shop, compared):
    compared([-0.002, -0.001])
    (shop / "models" / "new" / "scorecard.json").unlink()
    with pytest.raises(U.Refused, match="missing"):
        U.promote("new")
    assert live(shop) == ("old", "old")
    with pytest.raises(U.Refused, match="no earlier run"):
        U.rollback()


def test_a_locked_day_is_never_scored():
    with pytest.raises(U.Refused, match="not a validation day"):
        U.day_rows(date(2026, 11, 5), {})


class Says:
    """A model that always gives the same chance of a miss."""

    run_id, config, bar = "r", {}, {("*", -1): 0.5}

    def __init__(self, p, half_width):
        self.p, self.w = p, half_width

    def predict(self, df):
        return df.assign(p_model=self.p, arr_lo=-self.w, arr_hi=self.w)


def test_a_bad_day_is_put_in_words_and_a_good_one_is_quiet(monkeypatch):
    n = 1000
    y = np.arange(n) % 10 == 0  # one in ten, spread evenly
    late = np.linspace(-10, 10, n)
    df = pd.DataFrame({"miss": y, "in_late_final_min": late, "gap": 20.0, "mct_min": 10.0,
                       "slack_min": 10.0, "horizon_min": 60, "hub": "BHM"})  # fmt: skip
    monkeypatch.setattr(U, "day_rows", lambda *a: df)
    monkeypatch.setattr(U.BL, "predict", lambda bar, d: np.full(len(d), 0.3))
    assert U.score_day(Says(0.1, 8), date(2026, 10, 1))["alerts"] == []
    bad = " ".join(U.score_day(Says(0.9, 1), date(2026, 10, 1))["alerts"])
    assert "simple rule" in bad and "off by" in bad and "arrival ranges" in bad


def test_the_check_names_what_needs_a_person(shop, monkeypatch):
    loss = shop / "loss"
    loss.mkdir()
    assert U.check(reports=shop / "reports", loss=loss) == []
    (loss / "2026-12-23.json").write_text(json.dumps({"loss_pct": 100.0, "day_utc": "2026-12-23"}))
    U.write_json(
        shop / "reports" / "daily" / "2026-10-08.json", {"day": "2026-10-08", "alerts": ["x"]}
    )
    (shop / "models" / "old.joblib").unlink()
    text = " ".join(U.check("http://127.0.0.1:1", shop / "reports", loss))
    for part in ("model is missing", "2026-10-08: x", "lost 100%", "did not answer"):
        assert part in text

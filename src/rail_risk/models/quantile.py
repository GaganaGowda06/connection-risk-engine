"""LightGBM quantile models with conformalized quantile regression (CQR).

One model per quantile, with the minutes to arrival as a numeric feature and the route as a
category. The conformal offset is computed on a calibration block separately per horizon bucket,
and for the Mondrian variant also per route and observed lateness group at T, then applied to
the 0.1 to 0.9 band so that it reaches the nominal coverage within each group. Quantiles are
sorted per row so they never cross.

The target is either the destination delay (direct) or that delay minus the lateness at T
(residual), so the persistence forecast is the floor the residual model starts from.
"""

from dataclasses import dataclass, field
from itertools import product
from typing import Any

import lightgbm as lgb
import numpy as np
import pandas as pd

from rail_risk.features.snapshots import FEATURE_COLUMNS
from rail_risk.horizons import DEFAULT_BUCKET_EDGES, horizon_buckets
from rail_risk.lateness import DEFAULT_EDGES, lateness_base, lateness_groups, merge_groups
from rail_risk.logging import get_logger

TARGETS = ("direct", "residual")
CATEGORICAL = ("toc_code", "route_id")
DEFAULT_FEATURES = [*FEATURE_COLUMNS, "route_id"]
POOLED = "*"  # offsets over every route, used for a route with no calibration rows of its own


def pinball(y: np.ndarray, pred: np.ndarray, q: float) -> float:
    diff = y - pred
    return float(np.mean(np.maximum(q * diff, (q - 1) * diff)))


class Design:
    """Turns snapshot rows into a model matrix. Categories are fixed at fit time."""

    def __init__(self, columns: list[str] | None = None) -> None:
        self.columns = columns or DEFAULT_FEATURES
        self.categories: dict[str, list[str]] = {}

    def fit(self, df: pd.DataFrame) -> "Design":
        for col in CATEGORICAL:
            if col in self.columns:
                self.categories[col] = sorted(df[col].dropna().astype(str).unique())
        return self

    def transform(self, df: pd.DataFrame) -> pd.DataFrame:
        out = pd.DataFrame(index=df.index)
        for col in self.columns:
            if col in self.categories:
                v = df[col].astype(str)
                known = self.categories[col]  # a value never seen in training is missing
                out[col] = pd.Categorical(v.where(v.isin(known)), categories=known)
            else:
                out[col] = df[col].astype(float)
        return out


def sort_quantiles(raw: np.ndarray) -> np.ndarray:
    """Non-crossing quantiles: sort each row so lower <= median <= upper."""
    return np.sort(raw, axis=1)


def conformal_offset(y: np.ndarray, lo: np.ndarray, hi: np.ndarray, coverage: float) -> float:
    """CQR score quantile. Positive widens the band, negative narrows it.

    The level is ceil((n + 1) * coverage) / n, the finite-sample correction.
    """
    n = len(y)
    if n == 0:
        raise ValueError("no calibration rows")
    scores = np.maximum(lo - y, y - hi)
    level = min(1.0, np.ceil((n + 1) * coverage) / n)
    return float(np.quantile(scores, level, method="higher"))


def _one_sided_offset(residual: np.ndarray, q: float) -> float:
    """Conformal shift for quantile level q: the finite-sample q-quantile of y minus the model."""
    n = len(residual)
    level = min(1.0, np.ceil((n + 1) * q) / n)
    return float(np.quantile(residual, level, method="higher"))


def apply_offset(
    lo: np.ndarray, med: np.ndarray, hi: np.ndarray, offset: float
) -> tuple[np.ndarray, np.ndarray]:
    """Widen (or narrow) the band by the offset, keeping lower <= median <= upper.

    Narrowing is clipped at the median, which can only widen the band again, so the clip never
    costs coverage.
    """
    return np.minimum(lo - offset, med), np.maximum(hi + offset, med)


def _routes(df: pd.DataFrame) -> np.ndarray:
    if "route_id" not in df.columns:
        return np.full(len(df), POOLED, dtype=object)
    return df["route_id"].astype(str).to_numpy(dtype=object)


@dataclass
class QuantileFit:
    design: Design
    quantiles: tuple[float, ...]
    boosters: dict[float, lgb.Booster]
    params: dict[str, Any]
    best_iteration: int
    coverage: float
    target: str = "direct"
    interval: tuple[float, float] | None = None  # quantile levels bounding the CQR interval
    dist_offsets: dict[tuple[str, int, int], dict[float, float]] = field(default_factory=dict)
    global_offsets: dict[int, float] = field(default_factory=dict)  # horizon bucket -> offset
    offsets: dict[tuple[str, int, int], float] = field(
        default_factory=dict
    )  # (route, bucket, group)
    group_map: dict[tuple[str, int], dict[int, int]] = field(default_factory=dict)
    merges: list[dict[str, Any]] = field(default_factory=list)
    edges: tuple[float, ...] = DEFAULT_EDGES
    hedges: tuple[float, ...] = DEFAULT_BUCKET_EDGES

    @property
    def _lo(self) -> int:
        return self.quantiles.index(self.interval[0]) if self.interval else 0

    @property
    def _hi(self) -> int:
        return self.quantiles.index(self.interval[1]) if self.interval else len(self.quantiles) - 1

    @property
    def _mid(self) -> int:
        return self.quantiles.index(0.5) if 0.5 in self.quantiles else len(self.quantiles) // 2

    def raw(self, df: pd.DataFrame) -> np.ndarray:
        """Sorted quantiles on the delay scale. A residual model adds the lateness at T back."""
        x = self.design.transform(df)
        preds = np.column_stack([self.boosters[q].predict(x) for q in self.quantiles])
        if self.target == "residual":
            preds = preds + lateness_base(df)[:, None]
        return sort_quantiles(preds)

    def _cells(self, df: pd.DataFrame) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Per row: the route key to use, the horizon bucket and the merged lateness group.

        A route with no calibration rows in the row's bucket uses the pooled offsets.
        """
        buckets = horizon_buckets(df["horizon_min"].to_numpy(dtype=float), self.hedges)
        groups = lateness_groups(df, self.edges)
        routes = np.array(
            [
                r if (r, int(b)) in self.group_map else POOLED
                for r, b in zip(_routes(df), buckets, strict=True)
            ],
            dtype=object,
        )
        merged = np.array(
            [
                self.group_map[(r, int(b))][int(g)]
                for r, b, g in zip(routes, buckets, groups, strict=True)
            ]
        )
        return routes, buckets, merged

    def predict(
        self, df: pd.DataFrame, mode: str = "mondrian"
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """(point, lower, upper) after the conformal adjustment for each row's cell.

        mode "mondrian" uses the offset of the row's route, horizon bucket and lateness group,
        "global" the horizon bucket's alone.
        """
        raw = self.raw(df)
        lo, med, hi = raw[:, self._lo], raw[:, self._mid], raw[:, self._hi]
        if mode == "global":
            buckets = horizon_buckets(df["horizon_min"].to_numpy(dtype=float), self.hedges)
            offset = np.array([self.global_offsets[int(b)] for b in buckets])
        else:
            routes, buckets, groups = self._cells(df)
            offset = np.array(
                [
                    self.offsets[(r, int(b), int(g))]
                    for r, b, g in zip(routes, buckets, groups, strict=True)
                ]
            )
        new_lo, new_hi = apply_offset(lo, med, hi, offset)
        return med, new_lo, new_hi

    def calibrate(
        self,
        df: pd.DataFrame,
        edges: tuple[float, ...] = DEFAULT_EDGES,
        min_rows: int = 30,
        hedges: tuple[float, ...] = DEFAULT_BUCKET_EDGES,
    ) -> "QuantileFit":
        """Offsets per horizon bucket (global) and per route, bucket and lateness group.

        A group with fewer than `min_rows` calibration rows is merged into its neighbour, and
        each merge is logged. A pooled set over all routes backs up a route with no rows.
        """
        log = get_logger("conformal")
        self.edges, self.hedges = tuple(edges), tuple(hedges)
        raw = self.raw(df)
        y_all = df["label_delay_min"].to_numpy(dtype=float)
        groups_all = lateness_groups(df, self.edges)
        buckets_all = horizon_buckets(df["horizon_min"].to_numpy(dtype=float), self.hedges)
        routes_all = _routes(df)
        for b in sorted(set(buckets_all.tolist())):
            m = buckets_all == b
            self.global_offsets[int(b)] = conformal_offset(
                y_all[m], raw[m, self._lo], raw[m, self._hi], self.coverage
            )
        for route in [*sorted(set(routes_all.tolist()) - {POOLED}), POOLED]:
            in_route = np.ones(len(df), bool) if route == POOLED else routes_all == route
            for b in sorted(set(buckets_all[in_route].tolist())):
                idx = np.flatnonzero(in_route & (buckets_all == b))
                y, g = y_all[idx], groups_all[idx]
                lo, hi = raw[idx, self._lo], raw[idx, self._hi]
                counts = {k: int((g == k).sum()) for k in range(len(self.edges) + 2)}
                mapping, merges = merge_groups(counts, min_rows)
                self.group_map[(route, int(b))] = mapping
                for small, into in merges:
                    record = {"route": route, "bucket": int(b), "merged": small, "into": into,
                              "counts": counts}  # fmt: skip
                    self.merges.append(record)
                    log.info("lateness_group_merged", target=self.target, **record)
                for rep in sorted(set(mapping.values())):
                    mask = np.isin(g, [k for k, v in mapping.items() if v == rep])
                    self.offsets[(route, int(b), rep)] = conformal_offset(
                        y[mask], lo[mask], hi[mask], self.coverage
                    )
                    # one-sided offsets for every quantile level, same groups and merges
                    self.dist_offsets[(route, int(b), rep)] = {
                        q: _one_sided_offset(y[mask] - raw[idx][mask, k], q)
                        for k, q in enumerate(self.quantiles)
                    }
        return self

    def distribution(self, df: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
        """(levels, quantiles) of the predictive delay: one row of calibrated quantiles per row.

        Each level is shifted by the Mondrian one-sided offset of the row's route, horizon
        bucket and lateness group, then the row is sorted so the quantile function is monotone.
        """
        raw = self.raw(df)
        routes, buckets, groups = self._cells(df)
        out = raw.copy()
        for i, (r, b, g) in enumerate(zip(routes, buckets, groups, strict=True)):
            offs = self.dist_offsets[(r, int(b), int(g))]
            out[i] = raw[i] + np.array([offs[q] for q in self.quantiles])
        return np.asarray(self.quantiles), np.sort(out, axis=1)


def _booster(
    params: dict[str, Any],
    x_train: pd.DataFrame,
    y_train: np.ndarray,
    q: float,
    rounds: int,
    valid: tuple[pd.DataFrame, np.ndarray] | None,
    early_stopping: int,
    seed: int,
) -> lgb.Booster:
    full = {
        "objective": "quantile",
        "alpha": q,
        "metric": "quantile",
        "verbosity": -1,
        "seed": seed,
        "deterministic": True,
        "force_row_wise": True,
        **params,
    }
    train_set = lgb.Dataset(x_train, y_train, categorical_feature="auto", free_raw_data=False)
    callbacks = []
    valid_sets = []
    if valid is not None:
        valid_sets = [lgb.Dataset(valid[0], valid[1], reference=train_set)]
        callbacks = [lgb.early_stopping(early_stopping, verbose=False)]
    return lgb.train(full, train_set, rounds, valid_sets=valid_sets, callbacks=callbacks)


def _target_values(df: pd.DataFrame, target: str) -> np.ndarray:
    """What the models learn: the delay, or the delay minus the lateness at T."""
    y = df["label_delay_min"].to_numpy(dtype=float)
    return y - lateness_base(df) if target == "residual" else y


def grid_combinations(grid: dict[str, list[Any]]) -> list[dict[str, Any]]:
    keys = list(grid)
    return [dict(zip(keys, values, strict=True)) for values in product(*grid.values())]


def fit_quantile(
    train: pd.DataFrame,
    tune: pd.DataFrame,
    calibrate: pd.DataFrame,
    cfg: dict[str, Any],
    columns: list[str] | None = None,
    target: str = "direct",
) -> tuple[QuantileFit, list[dict[str, Any]]]:
    """Grid search by validation pinball, early stopping on the median model, then CQR.

    The lower and upper models reuse the median model's best iteration count. Returns the fit
    and the grid results. `tune` and `calibrate` are the same frame unless validation was split.
    With target "residual" the models learn the delay minus the lateness at T, and `raw` adds
    it back, so every score and offset is on the delay scale.
    """
    if target not in TARGETS:
        raise ValueError(f"unknown target {target!r}")
    quantiles = tuple(cfg["quantiles"])
    interval = tuple(cfg.get("interval", (quantiles[0], quantiles[-1])))
    design = Design(columns).fit(train)
    x_train = design.transform(train)
    y_train = _target_values(train, target)
    x_tune = design.transform(tune)
    y_tune = _target_values(tune, target)
    fixed = {**cfg["fixed"], "num_threads": cfg["num_threads"]}
    mid = 0.5 if 0.5 in quantiles else quantiles[len(quantiles) // 2]

    results = []
    best: tuple[float, QuantileFit] | None = None
    for combo in grid_combinations(cfg["grid"]):
        params = {**fixed, **combo}
        median = _booster(
            params, x_train, y_train, mid, cfg["max_rounds"], (x_tune, y_tune),
            cfg["early_stopping_rounds"], cfg["seed"],
        )  # fmt: skip
        rounds = max(1, median.best_iteration)
        boosters = {mid: median}
        for q in quantiles:
            if q != mid:
                boosters[q] = _booster(params, x_train, y_train, q, rounds, None, 0, cfg["seed"])
        loss = float(
            np.mean(
                [
                    pinball(y_tune, boosters[q].predict(x_tune, num_iteration=rounds), q)
                    for q in quantiles
                ]
            )
        )
        results.append({**combo, "best_iteration": rounds, "val_pinball": loss})
        if best is None or loss < best[0]:
            best = (
                loss,
                QuantileFit(
                    design,
                    quantiles,
                    boosters,
                    params,
                    rounds,
                    cfg["nominal_coverage"],
                    target,
                    interval,
                ),
            )
    assert best is not None
    return best[1].calibrate(calibrate, *_mondrian(cfg)), results


def _mondrian(cfg: dict[str, Any]) -> tuple[tuple[float, ...], int, tuple[float, ...]]:
    m = cfg.get("mondrian", {})
    return (
        tuple(m.get("edges", DEFAULT_EDGES)),
        int(m.get("min_rows", 30)),
        tuple(float(e) for e in m.get("horizon_bucket_edges", DEFAULT_BUCKET_EDGES)),
    )


@dataclass
class QuantileModel:
    """One fit per target. Each horizon bucket uses the target with the lower tuning loss."""

    fits: dict[str, QuantileFit]
    choice: dict[int, str]  # horizon bucket -> target
    tune_pinball: dict[str, dict[int, float]]
    hedges: tuple[float, ...] = DEFAULT_BUCKET_EDGES

    def _by_bucket(self, df: pd.DataFrame):
        buckets = horizon_buckets(df["horizon_min"].to_numpy(dtype=float), self.hedges)
        for b in np.unique(buckets):
            yield int(b), np.flatnonzero(buckets == b)

    def predict(
        self, df: pd.DataFrame, mode: str = "mondrian"
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        point, lo, hi = (np.empty(len(df)) for _ in range(3))
        for b, idx in self._by_bucket(df):
            p, low, up = self.fits[self.choice[b]].predict(df.iloc[idx], mode)
            point[idx], lo[idx], hi[idx] = p, low, up
        return point, lo, hi

    def distribution(self, df: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
        """(levels, quantiles) per row from the target chosen for each row's horizon bucket."""
        levels = None
        out = None
        for b, idx in self._by_bucket(df):
            lv, q = self.fits[self.choice[b]].distribution(df.iloc[idx])
            if out is None:
                levels, out = lv, np.empty((len(df), q.shape[1]))
            out[idx] = q
        return levels, out

    @property
    def chosen(self) -> QuantileFit:
        """The fit used for the most buckets, for the parameters logged to MLflow."""
        names = list(self.choice.values())
        return self.fits[max(self.fits, key=names.count)]


def fit_models(
    train: pd.DataFrame,
    tune: pd.DataFrame,
    calibrate: pd.DataFrame,
    cfg: dict[str, Any],
    columns: list[str] | None = None,
) -> tuple[QuantileModel, dict[str, list[dict[str, Any]]]]:
    """Fit each candidate target, then keep the better one per horizon bucket by tuning loss."""
    hedges = _mondrian(cfg)[2]
    fits, grids, losses = {}, {}, {}
    for target in cfg.get("targets", list(TARGETS)):
        fit, grid = fit_quantile(train, tune, calibrate, cfg, columns, target)
        fits[target], grids[target] = fit, grid
        raw = fit.raw(tune)
        y = tune["label_delay_min"].to_numpy(dtype=float)
        buckets = horizon_buckets(tune["horizon_min"].to_numpy(dtype=float), hedges)
        losses[target] = {}
        for b in np.unique(buckets):
            idx = np.flatnonzero(buckets == b)
            losses[target][int(b)] = float(
                np.mean([pinball(y[idx], raw[idx, k], q) for k, q in enumerate(fit.quantiles)])
            )
    all_buckets = sorted({b for per in losses.values() for b in per})
    choice = {
        b: min(fits, key=lambda t, b=b: (losses[t].get(b, np.inf), list(fits).index(t)))
        for b in all_buckets
    }
    return QuantileModel(fits, choice, losses, hedges), grids

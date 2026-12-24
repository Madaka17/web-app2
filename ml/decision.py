"""Quality score and three-way decision for asking-price predictions.

WQS-lite: a weighted quantile sum in the spirit of Yao (2010), reduced to an
equal-weight mean of four components, each in [0, 1]:
- agreement: how closely the per-model prices agree, relative to the ensemble.
- local / size / district: how many comparable sales back the estimate, on a
  log scale that saturates at DEPTH_FULL comparables.

Decision thresholds (alpha for accept, beta for reject) are fitted on the
calibration fold only, so the held-out evaluation stays untouched. A group is
accepted when its within-20% rate reaches ACCEPT_HIT and rejected when it stays
at or below REJECT_HIT; each group must hold at least MIN_SHARE of the rows.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
from sklearn.dummy import DummyClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

from prepare_data import PROPERTY_TYPES

SPREAD_FULL = 0.30
DEPTH_FULL = 30
ACCEPT_HIT = 80.0
REJECT_HIT = 50.0
MIN_SHARE = 0.05
# Accept target: a single price is shown only where MdAPE is at most this.
ACCEPT_MDAPE = 10.0
# Rows a candidate accept group needs before its MdAPE is trusted.
MIN_ACCEPT_ROWS = 50
# A candidate must hold ACCEPT_MDAPE at this bootstrap confidence, so small
# slices that pass by luck are rejected.
ACCEPT_CONF = 0.8
N_BOOT = 200
BOOT_SEED = 42

_FACT_COLUMNS = ("bedrooms", "bathrooms", "building_age", "land_sqwa", "floors", "project_key")
_LOG_COLUMNS = {"proj_n": "log1p(proj_n)", "knn_dist_m": "log1p(knn_dist_m)",
                "comp_n": "log1p(comp_n)"}

_DEPTH_COLUMNS = {"local": "sd_n", "size": "band_n", "district": "dt_n"}


def _depth(values: np.ndarray) -> np.ndarray:
    return np.minimum(1.0, np.log1p(values) / np.log1p(DEPTH_FULL))


def components(
    per_model: dict[str, np.ndarray], ensemble: np.ndarray, featured: pd.DataFrame
) -> pd.DataFrame:
    """Four score components per row, each in [0, 1].

    `ensemble` must be positive and finite: the spread is divided by it.
    """
    stacked =np.vstack([np.asarray(p, dtype=float) for p in per_model.values()])
    ens = np.asarray(ensemble, dtype=float)
    spread = (stacked.max(axis=0) - stacked.min(axis=0)) / ens
    out = {"agreement": np.clip(1.0 - spread / SPREAD_FULL, 0.0, 1.0)}
    for name, column in _DEPTH_COLUMNS.items():
        out[name] = _depth(featured[column].to_numpy(dtype=float))
    return pd.DataFrame(out, index=featured.index)[["agreement", "local", "size", "district"]]


def _known(featured: pd.DataFrame, column: str) -> np.ndarray:
    """True where the column exists and the value is neither NaN nor -1."""
    if column not in featured.columns:
        return np.zeros(len(featured), dtype=bool)
    values = featured[column]
    return (values.notna() & (values != -1)).to_numpy()


def _numeric(featured: pd.DataFrame, column: str) -> np.ndarray:
    """Values as float; unknown (absent, NaN or -1) becomes 0."""
    if column not in featured.columns:
        return np.zeros(len(featured))
    values = pd.to_numeric(featured[column], errors="coerce").to_numpy(dtype=float)
    return np.where(_known(featured, column), values, 0.0)


def confidence_features(comp: pd.DataFrame, featured: pd.DataFrame) -> pd.DataFrame:
    """Inputs to the learned P(error <= ACCEPT_MDAPE): the four WQS components,
    comparable depth and dispersion, how many listing facts are known, and the
    property type as one-hot columns in PROPERTY_TYPES order."""
    out = {
        "agreement": comp["agreement"].to_numpy(dtype=float),
        "local": comp["local"].to_numpy(dtype=float),
        "size": comp["size"].to_numpy(dtype=float),
        "district": comp["district"].to_numpy(dtype=float),
    }
    for column, name in _LOG_COLUMNS.items():
        out[name] = np.log1p(np.clip(_numeric(featured, column), 0.0, None))
    out["knn_iqr"] = _numeric(featured, "knn_iqr")
    out["n_known_facts"] = sum(_known(featured, c).astype(float) for c in _FACT_COLUMNS)
    types = featured["collateral_type"].to_numpy()
    for ptype in PROPERTY_TYPES:
        out[f"collateral_{ptype}"] = (types == ptype).astype(float)
    ordered = ["agreement", "local", "size", "district", "log1p(proj_n)", "knn_iqr",
               "log1p(knn_dist_m)", "log1p(comp_n)", "n_known_facts"]
    ordered += [f"collateral_{t}" for t in PROPERTY_TYPES]
    return pd.DataFrame(out, index=featured.index)[ordered]


def fit_confidence(X: pd.DataFrame, ape: np.ndarray) -> Pipeline:
    """Logistic model of P(ape <= ACCEPT_MDAPE). A one-class target (all rows
    accurate or all inaccurate) falls back to the class prior."""
    y = (np.asarray(ape, dtype=float) <= ACCEPT_MDAPE).astype(int)
    if len(np.unique(y)) < 2:
        model = DummyClassifier(strategy="prior")
    else:
        model = LogisticRegression(C=1.0, max_iter=1000)
    pipe = Pipeline([("scale", StandardScaler()), ("model", model)])
    pipe.fit(X, y)
    return pipe


def fit_type_threshold(p: np.ndarray, ape: np.ndarray) -> dict:
    """Per-type accept cut on P(error <= 10%) plus the old reject cut.

    alpha is the lowest candidate where rows with p >= alpha number at least
    MIN_ACCEPT_ROWS and the accepted group clears ACCEPT_MDAPE with a margin.
    The margin is a bootstrap: N_BOOT resamples (with replacement, seeded by
    BOOT_SEED) of the accepted ape values give N_BOOT medians, and the
    ACCEPT_CONF quantile of those medians must be at most ACCEPT_MDAPE. Small
    groups therefore need a lower plain median to pass. Candidates whose plain
    median already exceeds ACCEPT_MDAPE are skipped before bootstrapping.
    accept_mdape is the plain median of the accepted rows and accept_mdape_p80
    is the bootstrap quantile (None when alpha is None). beta keeps the
    within-20 rule of fit_thresholds, applied below alpha.
    """
    p = np.asarray(p, dtype=float)
    ape = np.asarray(ape, dtype=float)
    n = int(len(p))
    if n == 0:
        return {"alpha": None, "beta": None, "n": 0, "accept_share": 0.0,
                "accept_mdape": None, "accept_mdape_p80": None}
    candidates = np.unique(np.quantile(p, np.linspace(0.01, 0.99, 99)))
    rng = np.random.default_rng(BOOT_SEED)

    alpha = None
    accept_share, accept_mdape, accept_p80 = 0.0, None, None
    for c in candidates:
        mask = p >= c
        if mask.sum() < MIN_ACCEPT_ROWS:
            continue
        accepted = ape[mask]
        plain = float(np.median(accepted))
        if plain > ACCEPT_MDAPE:
            continue
        k = len(accepted)
        idx = rng.integers(0, k, size=(N_BOOT, k))
        p80 = float(np.quantile(np.median(accepted[idx], axis=1), ACCEPT_CONF))
        if p80 <= ACCEPT_MDAPE:
            alpha = float(c)
            accept_share = float(mask.mean())
            accept_mdape = plain
            accept_p80 = p80
            break

    beta = None
    for c in candidates[::-1]:
        if alpha is not None and not c < alpha:
            continue
        mask = p < c
        if mask.mean() >= MIN_SHARE and _within20(ape, mask) <= REJECT_HIT:
            beta = float(c)
            break

    return {"alpha": alpha, "beta": beta, "n": n,
            "accept_share": accept_share, "accept_mdape": accept_mdape,
            "accept_mdape_p80": accept_p80}


def wqs(comp: pd.DataFrame) -> np.ndarray:
    return comp[["agreement", "local", "size", "district"]].mean(axis=1).to_numpy()


def _within20(ape: np.ndarray, mask: np.ndarray) -> float:
    if not mask.any():
        return 0.0
    return 100.0 * float(np.mean(ape[mask] <= 20.0))


def fit_thresholds(score: np.ndarray, ape: np.ndarray) -> dict:
    score = np.asarray(score, dtype=float)
    ape = np.asarray(ape, dtype=float)
    if len(score) == 0:
        return {"alpha": None, "beta": None, "n": 0}
    candidates = np.unique(np.quantile(score, np.linspace(0.01, 0.99, 99)))

    alpha = None
    for c in candidates:
        mask = score >= c
        if mask.mean() >= MIN_SHARE and _within20(ape, mask) >= ACCEPT_HIT:
            alpha = float(c)
            break

    beta = None
    for c in candidates[::-1]:
        if alpha is not None and not c < alpha:
            continue
        mask = score < c
        if mask.mean() >= MIN_SHARE and _within20(ape, mask) <= REJECT_HIT:
            beta = float(c)
            break

    return {"alpha": alpha, "beta": beta, "n": int(len(score))}


def decide(score: np.ndarray, alpha: float | None, beta: float | None) -> np.ndarray:
    score = np.asarray(score, dtype=float)
    labels = np.full(len(score), "defer", dtype=object)
    accept = np.zeros(len(score), dtype=bool) if alpha is None else score >= alpha
    reject = np.zeros(len(score), dtype=bool) if beta is None else score < beta
    labels[reject & ~accept] = "reject"
    labels[accept] = "accept"
    return labels


def screening(labels: np.ndarray, pred: np.ndarray, actual: np.ndarray) -> dict:
    labels = np.asarray(labels, dtype=object)
    pred = np.asarray(pred, dtype=float)
    actual = np.asarray(actual, dtype=float)
    ape = np.abs(pred - actual) / actual * 100.0
    total = len(labels)
    report = {}
    for label in dict.fromkeys(labels.tolist()):
        mask = labels == label
        report[label] = {
            "n": int(mask.sum()),
            "share_pct": 100.0 * float(mask.sum()) / total,
            "MdAPE": float(np.median(ape[mask])),
            "within_20pct": 100.0 * float(np.mean(ape[mask] <= 20.0)),
        }
    return report

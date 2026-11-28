"""Fit-row label noise filter.

A fit row is dropped when its price per sqm sits far from what comparables on
record say about it. Each row is priced out-of-fold (by the other folds only),
so a row never anchors itself.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from prepare_data import FOLD_SEED, OOF_FOLDS, add_features, build_reference, log_ppsqm

# Anchors in order of preference: the project, the 1 km neighbourhood, then the
# sub-district. Each applies only when it has at least min_n rows behind it.
_ANCHORS = (("proj_ppsqm", "proj_n"), ("geo1_ppsqm", "geo1_n"), ("sd_ppsqm", "sd_n"))


def noise_mask(fit_rows: pd.DataFrame, max_log_gap: float, min_n: int = 5) -> np.ndarray:
    """True for each fit row to drop: its log price per sqm is more than
    max_log_gap away from the first anchor that has min_n rows behind it.
    Rows with no anchor are never dropped."""
    n = len(fit_rows)
    drop = np.zeros(n, dtype=bool)
    if n == 0:
        return drop

    fold = np.random.default_rng(FOLD_SEED).integers(0, OOF_FOLDS, n)
    own = log_ppsqm(fit_rows)
    for k in range(OOF_FOLDS):
        rows = np.flatnonzero(fold == k)
        if not len(rows):
            continue
        others = fit_rows.iloc[np.flatnonzero(fold != k)]
        described = add_features(fit_rows.iloc[rows], build_reference(others))

        anchor = np.full(len(rows), np.nan)
        for med_col, n_col in _ANCHORS:
            take = np.isnan(anchor) & (described[n_col].to_numpy(dtype=float) >= min_n)
            anchor[take] = described[med_col].to_numpy(dtype=float)[take]

        has = ~np.isnan(anchor)
        far = np.zeros(len(rows), dtype=bool)
        far[has] = np.abs(own[rows][has] - anchor[has]) > max_log_gap
        drop[rows] = far
    return drop

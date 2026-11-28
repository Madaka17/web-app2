"""Per-type stacking: blend weights for the base models, fit on log-ppsqm predictions.

Weights come from non-negative least squares with no intercept, normalised to sum
to one. A type with fewer than `min_rows` rows falls back to the global weights.
"""

from __future__ import annotations

import numpy as np
from scipy.optimize import nnls

MODELS = ("CatBoost", "LightGBM", "XGBoost")


def _weights(matrix: np.ndarray, y: np.ndarray) -> dict:
    w, _ = nnls(matrix, y)
    total = w.sum()
    if total <= 0:
        w = np.full(len(MODELS), 1 / len(MODELS))
    else:
        w = w / total
    return {m: float(v) for m, v in zip(MODELS, w)}


def _matrix(pred_log: dict, mask=None) -> np.ndarray:
    cols = [np.asarray(pred_log[m], dtype=float) for m in MODELS]
    matrix = np.column_stack(cols)
    return matrix if mask is None else matrix[mask]


def fit_stacker(pred_log: dict, y_log: np.ndarray, types: np.ndarray,
                min_rows: int = 200) -> dict:
    y = np.asarray(y_log, dtype=float)
    types = np.asarray(types)
    matrix = _matrix(pred_log)
    global_w = _weights(matrix, y)
    by_type = {}
    for t in sorted(set(types.tolist())):
        mask = types == t
        if int(mask.sum()) >= min_rows:
            by_type[str(t)] = _weights(matrix[mask], y[mask])
    return {"global": global_w, "by_type": by_type}


def apply_stacker(stacker: dict, pred_log: dict, types: np.ndarray) -> np.ndarray:
    matrix = _matrix(pred_log)
    types = np.asarray(types)
    out = np.empty(len(types), dtype=float)
    for t in set(types.tolist()):
        mask = types == t
        w = stacker["by_type"].get(str(t), stacker["global"])
        out[mask] = matrix[mask] @ np.array([w[m] for m in MODELS])
    return out


def blend_prices(per_model: dict, area: np.ndarray, types: np.ndarray,
                 weights: dict, stacker: dict | None = None) -> np.ndarray:
    """The served ensemble's price in baht, from each base model's price in baht.

    With a stacker, the per-type log-ppsqm blend is applied and converted back to
    baht; without one, the global baht-space weights are used. The one blend shared
    by train_models, evaluate-style scoring, calibrate and the API.
    """
    if stacker is None:
        return sum(weights[n] * np.asarray(per_model[n], dtype=float) for n in per_model)
    area = np.asarray(area, dtype=float)
    pred_log = {m: np.log(np.asarray(per_model[m], dtype=float) / area) for m in MODELS}
    return np.exp(apply_stacker(stacker, pred_log, types)) * area

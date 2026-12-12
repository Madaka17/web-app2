"""Tests for comparing two runs on the rows they share (keyed by exact_key)."""
from __future__ import annotations

import pandas as pd
import pytest

from compare_runs import summarize


def _run(keys, ensembles, actual=100.0, collateral="condo"):
    return pd.DataFrame({
        "exact": [str(k) for k in keys],
        "collateral_type": [collateral] * len(keys),
        "actual": [float(actual)] * len(keys),
        "ensemble": [float(e) for e in ensembles],
    })


def test_summarize_shared_rows_only():
    a = _run([1, 2, 3], [100, 100, 100])
    b = _run([2, 3, 4], [100, 100, 100])
    out = summarize(a, b, min_rows=1)
    assert out["rows"] == 2


def test_summarize_values():
    # Two shared rows, both actual 100. Run a predicts 105 and 120: APE 5 and 20,
    # so MdAPE is the median 12.5 and one of two rows is within 10%.
    a = _run([1, 2], [105, 120])
    b = _run([1, 2], [100, 100])
    out = summarize(a, b, min_rows=1)
    assert out["a"]["MdAPE"] == pytest.approx(12.5)
    assert out["a"]["Within_10Pct"] == pytest.approx(50.0)
    assert out["b"]["MdAPE"] == pytest.approx(0.0)
    assert out["b"]["Within_10Pct"] == pytest.approx(100.0)


def test_summarize_restricts_to_given_keys():
    a = _run([1, 2, 3], [100, 100, 100])
    b = _run([1, 2, 3], [100, 100, 100])
    out = summarize(a, b, keys={"1", "3"}, min_rows=1)
    assert out["rows"] == 2


def test_summarize_per_collateral_type():
    a = pd.concat([_run([1], [105], collateral="condo"),
                   _run([2], [150], collateral="house")], ignore_index=True)
    b = pd.concat([_run([1], [100], collateral="condo"),
                   _run([2], [100], collateral="house")], ignore_index=True)
    out = summarize(a, b, min_rows=1)
    assert out["by_type"]["condo"]["rows"] == 1
    assert out["by_type"]["house"]["a"]["MdAPE"] == pytest.approx(50.0)


def test_compare_requires_overlap():
    a = _run([1, 2, 3], [100, 100, 100])
    b = _run([1, 2, 3], [100, 100, 100])
    with pytest.raises(ValueError):
        summarize(a, b, min_rows=5000)


def test_metrics_match_train_models_definition():
    import numpy as np
    from train_models import metrics

    actual = np.array([100.0, 200.0, 50.0, 400.0])
    pred = np.array([104.0, 230.0, 60.0, 380.0])
    a = _run([1, 2, 3, 4], pred)
    a["actual"] = actual
    b = _run([1, 2, 3, 4], actual)
    out = summarize(a, b, min_rows=1)
    ref = metrics(actual, pred)
    assert out["a"]["MdAPE"] == pytest.approx(ref["MdAPE"])
    assert out["a"]["Within_10Pct"] == pytest.approx(ref["Within_10Pct"])

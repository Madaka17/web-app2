"""Stale-listing variants: listing age helper, fit-only drop, feature switch, sweep config."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ML_DIR = Path(__file__).parent


def test_listing_age_days():
    from prepare_data import listing_age_days
    snapshot = pd.Series(["2026-12-12", "2026-12-12", "2026-12-12"], index=[4, 5, 6])
    posted = pd.Series(pd.to_datetime(["2026-12-02", "2026-12-20", None], utc=True), index=[4, 5, 6])
    age = listing_age_days(snapshot, posted)
    assert list(age.index) == [4, 5, 6]
    assert age[4] == 10.0
    assert age[5] == 0.0
    assert np.isnan(age[6])


def test_fit_stale_drop_parsing():
    from train_models import fit_stale_drop
    assert fit_stale_drop({}) is None
    assert fit_stale_drop({"OPENPLOT_STALE_DROP": "  "}) is None
    assert fit_stale_drop({"OPENPLOT_STALE_DROP": "365"}) == 365
    for bad in ("abc", "0", "-5"):
        with pytest.raises(ValueError, match="OPENPLOT_STALE_DROP"):
            fit_stale_drop({"OPENPLOT_STALE_DROP": bad})


def test_apply_stale_drop_fit_only():
    from train_models import apply_stale_drop
    train_all = pd.DataFrame({
        "fold": ["fit", "fit", "fit", "fit", "val", "test"],
        "listing_age_d": [400.0, 100.0, np.nan, 900.0, 800.0, 800.0],
        "source": ["baania", "ddproperty", "baania", "dotproperty", "baania", "baania"],
    })
    kept, report = apply_stale_drop(train_all, 365)
    # fit rows older than 365 days go (400 baania, 900 dotproperty); NaN-age fit row stays;
    # val and test rows are untouched even though they are old.
    assert list(kept["listing_age_d"].fillna(-1)) == [100.0, -1.0, 800.0, 800.0]
    assert list(kept["fold"]) == ["fit", "fit", "val", "test"]
    assert report == {
        "days": 365,
        "dropped": 2,
        "dropped_by_source": {"baania": 1, "dotproperty": 1},
        "fit_rows_left": 2,
    }


def _run_py(code, env_extra):
    env = {k: v for k, v in os.environ.items() if k != "OPENPLOT_STALE_FEATURE"}
    env["PYTHONIOENCODING"] = "utf-8"
    env.update(env_extra)
    return subprocess.run([sys.executable, "-c", code], cwd=ML_DIR, env=env,
                          capture_output=True, text=True, encoding="utf-8", timeout=300)


def test_stale_feature_switch_subprocess():
    code = (
        "import json, prepare_data as p\n"
        "print(json.dumps([\"listing_age_d\" in p.FEATURES, \"source\" in p.FEATURES,\n"
        "                  \"source\" in p.CATEGORICAL]))\n"
    )
    on = _run_py(code, {"OPENPLOT_STALE_FEATURE": "1"})
    assert on.returncode == 0, on.stderr
    assert json.loads(on.stdout.strip().splitlines()[-1]) == [True, True, True]
    off = _run_py(code, {})
    assert off.returncode == 0, off.stderr
    assert json.loads(off.stdout.strip().splitlines()[-1]) == [False, False, False]


def test_form_view_serves_fresh_ddproperty_subprocess():
    code = (
        "import json, pandas as pd, prepare_data as p\n"
        "df = pd.DataFrame({'source': ['baania', 'baania'], 'listing_age_d': [900.0, 900.0]})\n"
        "out = p.form_view(df)\n"
        "print(json.dumps([float(out['listing_age_d'].iloc[0]), out['source'].iloc[0]]))\n"
    )
    r = _run_py(code, {"OPENPLOT_STALE_FEATURE": "1"})
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout.strip().splitlines()[-1]) == [0.0, "ddproperty"]


def test_sweep_config_stale():
    import fit_clean_sweep as fcs
    stale = fcs.sweep_config(["--stale"])
    assert stale["stale"] == (365, 730)
    assert stale["stale_feature"] is False
    assert stale["out_name"] == "sweep_stale.json"
    feat = fcs.sweep_config(["--stale-feature"])
    assert feat["stale_feature"] is True
    assert feat["stale"] == ()
    assert feat["out_name"] == "sweep_stale_feature.json"
    assert fcs.sweep_config([])["stale"] == ()
    assert fcs.sweep_config([])["stale_feature"] is False

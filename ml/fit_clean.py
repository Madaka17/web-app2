"""Fit-only cleaning: flags dirty rows in the training fold so they never shape the model.

Nothing here touches the val/cal folds or the test frame; those are scored as they are.
Each function works on the fit part and returns a boolean/str Series aligned to its index.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
from sklearn.neighbors import BallTree

from prepare_data import TARGET, _same_project

HOUSE_TYPES = {"บ้านเดี่ยว", "ทาวน์เฮ้าส์", "ที่ดิน"}
MAD_FLOOR = 0.05
MAD_SCALE = 1.4826
UNIT_TOL = 0.15


def _log_ppsqm(df: pd.DataFrame) -> pd.Series:
    return np.log(df[TARGET].astype(float) / df["area_sqm"].astype(float))


def same_site_reposts(fit: pd.DataFrame, price_tol: float = 0.03) -> pd.Series:
    """True for fit rows that repeat a listing from the same source.

    Walks the same price-clustering as prepare_data.dedupe_near, but inside one source only.
    The latest posting of each cluster is kept (ties go to the last row).
    """
    drop = np.zeros(len(fit), dtype=bool)
    posted = pd.to_datetime(fit["posted"], utc=True, errors="coerce")
    usable = fit[["collateral_type", "district", "area_sqm"]].notna().all(axis=1).to_numpy()
    frame = pd.DataFrame({
        "t": fit["collateral_type"].to_numpy(),
        "d": fit["district"].to_numpy(),
        "a": fit["area_sqm"].round().to_numpy(),
        "b": fit["bedrooms"].to_numpy(),
        "s": fit["source"].to_numpy(),
        "p": fit[TARGET].to_numpy(dtype=float),
        "k": fit["project_key"].to_numpy(),
        "posted": posted.fillna(pd.Timestamp(0, tz="UTC")).to_numpy(),
        "pos": np.arange(len(fit)),
    })[usable]
    for _, grp in frame.groupby(["t", "d", "a", "b", "s"], dropna=False, sort=False):
        clusters: list[list] = []
        cur: list = []
        anchor = np.nan
        cluster_key = None
        for row in grp.sort_values("p", kind="stable").itertuples(index=False):
            if cur and row.p <= anchor * (1 + price_tol) and _same_project(row.k, cluster_key):
                cur.append(row)
                if pd.isna(cluster_key):
                    cluster_key = row.k
            else:
                if cur:
                    clusters.append(cur)
                cur, anchor, cluster_key = [row], row.p, row.k
        if cur:
            clusters.append(cur)
        for members in clusters:
            keeper = max(members, key=lambda r: (r.posted, r.pos))
            drop[[r.pos for r in members if r.pos != keeper.pos]] = True
    return pd.Series(drop, index=fit.index)


def heldout_copies(fit: pd.DataFrame, heldout: pd.DataFrame, price_tol: float = 0.03) -> pd.Series:
    """True for fit rows that match a held-out row (any source) on type, district,
    rounded area and bedrooms, with a compatible project_key and price within price_tol
    of the held-out price."""
    keys = ["collateral_type", "district", "_a", "bedrooms"]
    f = fit[["collateral_type", "district", "bedrooms", "project_key", TARGET]].assign(
        _a=fit["area_sqm"].round().to_numpy(), _pos=np.arange(len(fit)))
    h = heldout[["collateral_type", "district", "bedrooms", "project_key", TARGET]].assign(
        _a=heldout["area_sqm"].round().to_numpy())
    m = f.merge(h, on=keys, suffixes=("", "_h"))
    ok = np.array([_same_project(a, b) for a, b in zip(m["project_key"], m["project_key_h"])],
                  dtype=bool)
    ok &= ((m[TARGET] - m[f"{TARGET}_h"]).abs() <= price_tol * m[f"{TARGET}_h"]).to_numpy()
    drop = np.zeros(len(fit), dtype=bool)
    drop[m.loc[ok, "_pos"].to_numpy(dtype=int)] = True
    return pd.Series(drop, index=fit.index)


def _loo_median(values: np.ndarray, min_rows: int) -> np.ndarray:
    out = np.full(len(values), np.nan)
    if len(values) - 1 < min_rows:
        return out
    for i in range(len(values)):
        out[i] = np.median(np.delete(values, i))
    return out


def reference_log_ppsqm(fit: pd.DataFrame, min_rows: int = 5, k_nn: int = 15) -> pd.Series:
    """Leave-one-out median log price per sqm for each fit row.

    Order: same project and type (needs min_rows other rows); else the median of the k_nn
    nearest pinned same-type rows; else same sub-district and type (min_rows other rows);
    else NaN.
    """
    lp = _log_ppsqm(fit).to_numpy()
    ref = np.full(len(fit), np.nan)
    types = fit["collateral_type"].to_numpy()

    proj = fit["project_key"].notna().to_numpy()
    for _, idx in fit[proj].groupby(["project_key", "collateral_type"]).indices.items():
        pos = np.flatnonzero(proj)[idx]
        ref[pos] = _loo_median(lp[pos], min_rows)
    filled = ~np.isnan(ref)

    lat = fit["latitude"].to_numpy(dtype=float)
    lon = fit["longitude"].to_numpy(dtype=float)
    pinned = ~(np.isnan(lat) | np.isnan(lon))
    for t in np.unique(types[pinned]):
        tree_pos = np.flatnonzero(pinned & (types == t))
        if len(tree_pos) < 2:
            continue
        tree = BallTree(np.radians(np.column_stack([lat[tree_pos], lon[tree_pos]])),
                        metric="haversine")
        want = np.flatnonzero(pinned & (types == t) & ~filled)
        if len(want) == 0:
            continue
        k = min(k_nn + 1, len(tree_pos))
        _, ind = tree.query(np.radians(np.column_stack([lat[want], lon[want]])), k=k)
        for row, i_want in enumerate(want):
            self_at = int(np.flatnonzero(tree_pos == i_want)[0])
            neigh = [j for j in ind[row] if j != self_at][:k_nn]
            if neigh:
                ref[i_want] = np.median(lp[tree_pos[neigh]])
    filled = ~np.isnan(ref)

    sub = fit["sub_district"].notna().to_numpy()
    for _, idx in fit[sub].groupby(["sub_district", "collateral_type"]).indices.items():
        pos = np.flatnonzero(sub)[idx]
        loo = _loo_median(lp[pos], min_rows)
        take = ~filled[pos]
        ref[pos[take]] = loo[take]

    return pd.Series(ref, index=fit.index)


def price_flags(fit: pd.DataFrame, k: float) -> pd.Series:
    """Per fit row: ok, no_reference, price_x10, area_unit_x4 or outlier."""
    ref = reference_log_ppsqm(fit)
    resid = _log_ppsqm(fit) - ref
    has = resid.notna()
    types = fit["collateral_type"]

    med = resid.groupby(types).transform("median")
    mad = (resid - med).abs().groupby(types).transform("median")
    z = resid.abs() / (MAD_SCALE * mad.clip(lower=MAD_FLOOR))

    x10 = has & ((resid.abs() - np.log(10)).abs() < UNIT_TOL)
    x4 = has & ~x10 & types.isin(HOUSE_TYPES) & ((resid.abs() - np.log(4)).abs() < UNIT_TOL)
    outlier = has & ~x10 & ~x4 & (z > k)

    flags = pd.Series("ok", index=fit.index, dtype=object)
    flags[~has] = "no_reference"
    flags[outlier] = "outlier"
    flags[x4] = "area_unit_x4"
    flags[x10] = "price_x10"
    return flags


def fit_keep_mask(train_all: pd.DataFrame, test: pd.DataFrame, k: float) -> tuple[pd.Series, dict]:
    """True for every row kept in train_all. Non-fit rows are always kept."""
    fit_mask = train_all["fold"].eq("fit")
    fit = train_all[fit_mask]
    heldout = pd.concat([train_all[~fit_mask], test])

    repost = same_site_reposts(fit)
    fit1 = fit[~repost]
    copy = heldout_copies(fit1, heldout)
    fit2 = fit1[~copy]
    flags = price_flags(fit2, k)

    keep = pd.Series(True, index=train_all.index)
    keep[fit.index[repost]] = False
    keep[fit1.index[copy]] = False
    keep[flags.index[flags.isin(["price_x10", "area_unit_x4", "outlier"])]] = False

    report = {
        "k": k,
        "fit_in": int(len(fit)),
        "same_site_repost": int(repost.sum()),
        "heldout_copy": int(copy.sum()),
        "price_x10": int((flags == "price_x10").sum()),
        "area_unit_x4": int((flags == "area_unit_x4").sum()),
        "outlier": int((flags == "outlier").sum()),
        "no_reference_kept": int((flags == "no_reference").sum()),
    }
    report["fit_out"] = int(keep[fit_mask].sum())
    return keep, report

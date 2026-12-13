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


HOW_OPTIONS = ("median", "latest")


def _walk_clusters(gid: np.ndarray, price: np.ndarray, key: np.ndarray,
                   price_tol: float) -> tuple[np.ndarray, np.ndarray]:
    """Price walk inside each group. Returns (order, cid): the sort permutation by
    (gid, price) and the cluster id of each sorted row. A row joins the open cluster while
    its group is unchanged, its price is within price_tol of the cluster's first price, and
    its project key does not contradict the cluster's."""
    order = np.lexsort((price, gid))
    g_s, p_s, k_s = gid[order], price[order], key[order]
    cid = np.empty(len(order), dtype=int)
    cluster = -1
    anchor = np.nan
    cluster_key = None
    for i in range(len(order)):
        joins = (i > 0 and g_s[i] == g_s[i - 1] and p_s[i] <= anchor * (1 + price_tol)
                 and _same_project(k_s[i], cluster_key))
        if joins:
            if pd.isna(cluster_key):
                cluster_key = k_s[i]
        else:
            cluster += 1
            anchor, cluster_key = p_s[i], k_s[i]
        cid[i] = cluster
    return order, cid


def same_site_reposts(fit: pd.DataFrame, price_tol: float = 0.03) -> pd.Series:
    """True for fit rows that repeat a listing from the same source.

    Walks the same price-clustering as prepare_data.dedupe_near, but inside one source only.
    Rows are sorted once by (group, price); one flat pass then opens a new cluster when the
    group changes, the price leaves the cluster's first price by more than price_tol, or the
    project keys contradict. The latest posting of each cluster is kept (ties go to the last row).
    """
    drop = np.zeros(len(fit), dtype=bool)
    usable = fit[["collateral_type", "district", "area_sqm"]].notna().all(axis=1).to_numpy()
    rows = np.flatnonzero(usable)
    if len(rows) == 0:
        return pd.Series(drop, index=fit.index)
    sub = fit.iloc[rows]
    frame = pd.DataFrame({
        "t": sub["collateral_type"].to_numpy(),
        "d": sub["district"].to_numpy(),
        "a": sub["area_sqm"].round().to_numpy(),
        "b": sub["bedrooms"].to_numpy(),
        "s": sub["source"].to_numpy(),
    })
    gid = frame.groupby(["t", "d", "a", "b", "s"], dropna=False, sort=False).ngroup().to_numpy()
    price = sub[TARGET].to_numpy(dtype=float)
    key = sub["project_key"].to_numpy(dtype=object)
    posted = pd.to_datetime(sub["posted"], utc=True, errors="coerce").fillna(
        pd.Timestamp(0, tz="UTC")).astype("int64").to_numpy()

    order, cid = _walk_clusters(gid, price, key, price_tol)
    orig = rows[order]
    by_cluster = np.lexsort((orig, posted[order], cid))
    last = np.r_[cid[by_cluster][1:] != cid[by_cluster][:-1], True]
    keepers = orig[by_cluster][last]
    drop[orig] = True
    drop[keepers] = False
    return pd.Series(drop, index=fit.index)


def heldout_copies(fit: pd.DataFrame, heldout: pd.DataFrame, price_tol: float = 0.03) -> pd.Series:
    """True for fit rows that match a held-out row (any source) on type, district,
    rounded area and bedrooms, with a compatible project_key and price within price_tol
    of the held-out price."""
    keys = ["collateral_type", "district", "_a", "bedrooms"]
    f = fit[["collateral_type", "district", "bedrooms", "project_key", TARGET]].assign(
        _a=fit["area_sqm"].round().to_numpy(), _pos=np.arange(len(fit)))
    h = heldout[["collateral_type", "district", "bedrooms", "project_key", TARGET]].assign(
        _a=heldout["area_sqm"].round().to_numpy()).drop_duplicates()
    m = f.merge(h, on=keys, suffixes=("", "_h"))
    m = m[(m[TARGET] - m[f"{TARGET}_h"]).abs() <= price_tol * m[f"{TARGET}_h"]]
    a, b = m["project_key"], m["project_key_h"]
    m = m[a.isna() | b.isna() | (a == b)]
    drop = np.zeros(len(fit), dtype=bool)
    drop[m["_pos"].to_numpy(dtype=int)] = True
    return pd.Series(drop, index=fit.index)


def unit_clusters(fit: pd.DataFrame, price_tol: float) -> pd.Series:
    """Cluster id per fit row: copies of one unit, from any source.

    Groups by type, district, rounded area and bedrooms; inside a group the price walk
    of _walk_clusters joins rows into clusters. Rows with a missing type, district or area
    each get their own id.
    """
    usable = fit[["collateral_type", "district", "area_sqm"]].notna().all(axis=1).to_numpy()
    rows = np.flatnonzero(usable)
    cid_out = np.empty(len(fit), dtype=int)
    next_id = 0
    if len(rows):
        sub = fit.iloc[rows]
        frame = pd.DataFrame({
            "t": sub["collateral_type"].to_numpy(),
            "d": sub["district"].to_numpy(),
            "a": sub["area_sqm"].round().to_numpy(),
            "b": sub["bedrooms"].to_numpy(),
        })
        gid = frame.groupby(["t", "d", "a", "b"], dropna=False, sort=False).ngroup().to_numpy()
        price = sub[TARGET].to_numpy(dtype=float)
        key = sub["project_key"].to_numpy(dtype=object)
        order, cid = _walk_clusters(gid, price, key, price_tol)
        cid_out[rows[order]] = cid
        next_id = int(cid.max()) + 1
    unusable = np.flatnonzero(~usable)
    cid_out[unusable] = next_id + np.arange(len(unusable))
    return pd.Series(cid_out, index=fit.index)


def denoise_targets(fit: pd.DataFrame, price_tol: float, how: str) -> tuple[pd.Series, dict]:
    """New price per fit row: the median (how="median") or the price of the latest posting
    (how="latest", ties to the last row) of its copy cluster. Singletons keep their price.
    """
    if how not in HOW_OPTIONS:
        raise ValueError(f"how must be one of {HOW_OPTIONS}, got {how!r}")
    price = fit[TARGET].to_numpy(dtype=float)
    cid = unit_clusters(fit, price_tol).to_numpy()
    size = np.bincount(cid)
    clustered = size[cid] >= 2
    if how == "median":
        label = pd.Series(price).groupby(cid).transform("median").to_numpy()
    else:
        posted = pd.to_datetime(fit["posted"], utc=True, errors="coerce").fillna(
            pd.Timestamp(0, tz="UTC")).astype("int64").to_numpy()
        order = np.lexsort((np.arange(len(fit)), posted, cid))
        last = np.r_[cid[order][1:] != cid[order][:-1], True]
        winners = order[last]
        label = pd.Series(price[winners], index=cid[winners]).reindex(cid).to_numpy()
    new = np.where(clustered, label, price)
    change = np.abs(new[clustered] - price[clustered]) / price[clustered] * 100.0
    report = {
        "how": how,
        "price_tol": price_tol,
        "fit_rows": int(len(fit)),
        "clustered_rows": int(clustered.sum()),
        "clusters": int(np.unique(cid[clustered]).size),
        "median_abs_change_pct": float(np.median(change)) if change.size else 0.0,
    }
    return pd.Series(new, index=fit.index), report


def apply_denoise(train_all: pd.DataFrame, how: str, price_tol: float) -> tuple[pd.DataFrame, dict]:
    """Copy of train_all with TARGET replaced on fit rows only; val, cal and area are untouched."""
    fit_mask = train_all["fold"].eq("fit").to_numpy()
    new, report = denoise_targets(train_all.loc[fit_mask], price_tol, how)
    out = train_all.copy()
    out[TARGET] = out[TARGET].astype(float)
    out.loc[fit_mask, TARGET] = new.to_numpy()
    return out, report


def _loo_median(values: np.ndarray, min_rows: int) -> np.ndarray:
    """Median of all other values, for every element, from one sort.

    Removing the element at sorted position r shifts every later sorted index up by one,
    so the middle element(s) of the remaining m values are read from s by that offset.
    """
    v = np.asarray(values, dtype=float)
    n = len(v)
    m = n - 1
    if m < 1 or m < min_rows:
        return np.full(n, np.nan)
    order = np.argsort(v, kind="stable")
    s = v[order]
    r = np.empty(n, dtype=int)
    r[order] = np.arange(n)
    if m % 2 == 1:
        j = (m - 1) // 2
        return s[j + (j >= r)]
    j1 = m // 2 - 1
    j2 = m // 2
    return (s[j1 + (j1 >= r)] + s[j2 + (j2 >= r)]) / 2.0


def reference_log_ppsqm(fit: pd.DataFrame, min_rows: int = 5, k_nn: int = 15) -> pd.Series:
    """Leave-one-out median log price per sqm for each fit row.

    Order: same project and type (needs min_rows other rows); else the median of the k_nn
    nearest pinned same-type rows; else same sub-district and type (min_rows other rows);
    else NaN.
    """
    lp = _log_ppsqm(fit).to_numpy()
    ref = np.full(len(fit), np.nan)
    types = fit["collateral_type"].to_numpy()

    proj_pos = np.flatnonzero(fit["project_key"].notna().to_numpy())
    if len(proj_pos):
        g = pd.DataFrame({"k": fit["project_key"].to_numpy()[proj_pos],
                          "t": types[proj_pos], "lp": lp[proj_pos]})
        ref[proj_pos] = g.groupby(["k", "t"])["lp"].transform(
            lambda s: _loo_median(s.to_numpy(), min_rows)).to_numpy()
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
        self_at = np.searchsorted(tree_pos, want)
        is_self = ind == self_at[:, None]
        drop_col = is_self | ~is_self.any(axis=1, keepdims=True) & (np.arange(k) == k - 1)
        neigh = ind[~drop_col].reshape(len(want), k - 1)[:, :k_nn]
        ref[want] = np.median(lp[tree_pos[neigh]], axis=1)
    filled = ~np.isnan(ref)

    sub_pos = np.flatnonzero(fit["sub_district"].notna().to_numpy())
    if len(sub_pos):
        g = pd.DataFrame({"d": fit["sub_district"].to_numpy()[sub_pos], "t": types[sub_pos],
                          "lp": lp[sub_pos], "need": np.isnan(ref[sub_pos])})
        g = g[g.groupby(["d", "t"])["need"].transform("any")]
        if len(g):
            g["loo"] = g.groupby(["d", "t"])["lp"].transform(
                lambda s: _loo_median(s.to_numpy(), min_rows))
            hit = g.index[g["need"].to_numpy()]
            ref[sub_pos[hit]] = g.loc[g["need"], "loo"].to_numpy()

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


def fit_keep_mask(train_all: pd.DataFrame, test: pd.DataFrame, k: float,
                  dedupe: bool = True) -> tuple[pd.Series, dict]:
    """True for every row kept in train_all. Non-fit rows are always kept.

    dedupe=False is the label-only variant: same-site reposts and held-out copies are
    kept, and only the price flags (price_x10, area_unit_x4, outlier) drop rows."""
    fit_mask = train_all["fold"].eq("fit")
    fit = train_all[fit_mask]
    heldout = pd.concat([train_all[~fit_mask], test])

    if dedupe:
        repost = same_site_reposts(fit)
        fit1 = fit[~repost]
        copy = heldout_copies(fit1, heldout)
        fit2 = fit1[~copy]
    else:
        repost = pd.Series(False, index=fit.index)
        copy = pd.Series(False, index=fit.index)
        fit1 = fit
        fit2 = fit
    flags = price_flags(fit2, k)

    keep = pd.Series(True, index=train_all.index)
    keep[fit.index[repost]] = False
    keep[fit1.index[copy]] = False
    keep[flags.index[flags.isin(["price_x10", "area_unit_x4", "outlier"])]] = False

    report = {
        "k": k,
        "dedupe": dedupe,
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

"""Per-pin road features from the Bangkok OpenStreetMap index (see build_roads.py)."""
import os
from functools import lru_cache

import numpy as np
import pandas as pd
from sklearn.neighbors import BallTree

EARTH_M = 6_371_000.0
ROAD_FEATURES = ("road_major_m", "road_secondary_m", "road_tertiary_m",
                 "road_any_m", "road_any_class", "road_km_500m")
NO_ROAD_M = 20_000.0      # distance cap; also used when no road of that class exists
KM_RADIUS_M = 500.0
POINT_SPACING_M = 25.0
CHUNK = 50_000            # pins per query batch, keeps memory flat


class RoadIndex:
    def __init__(self, lat, lon, cls):
        self.lat = np.asarray(lat, dtype=float)
        self.lon = np.asarray(lon, dtype=float)
        self.cls = np.asarray(cls, dtype=np.int8)
        self._trees = {}

    def _tree(self, min_cls):
        """Lazily built haversine BallTree over points with cls >= min_cls."""
        if min_cls not in self._trees:
            idx = np.flatnonzero(self.cls >= min_cls)
            if len(idx) == 0:
                self._trees[min_cls] = (None, idx)
            else:
                pts = np.radians(np.column_stack([self.lat[idx], self.lon[idx]]))
                self._trees[min_cls] = (BallTree(pts, metric="haversine"), idx)
        return self._trees[min_cls]

    def features(self, lat, lon):
        lat = np.asarray(lat, dtype=float)
        lon = np.asarray(lon, dtype=float)
        n = len(lat)
        out = {c: np.full(n, -1.0) for c in ROAD_FEATURES}
        for start in range(0, n, CHUNK):
            sl = slice(start, min(start + CHUNK, n))
            part = self._features_chunk(lat[sl], lon[sl])
            for c in ROAD_FEATURES:
                out[c][sl] = part[c]
        df = pd.DataFrame(out)
        df["road_any_class"] = df["road_any_class"].astype(np.int64)
        return df

    def _features_chunk(self, lat, lon):
        out = {c: np.full(len(lat), -1.0) for c in ROAD_FEATURES}
        ok = np.isfinite(lat) & np.isfinite(lon)
        if ok.any():
            X = np.radians(np.column_stack([lat[ok], lon[ok]]))
            vals = {
                "road_major_m": self._nearest_m(4, X),
                "road_secondary_m": self._nearest_m(3, X),
                "road_tertiary_m": self._nearest_m(2, X),
                "road_any_m": self._nearest_m(0, X),
                "road_any_class": self._nearest_class(X),
                "road_km_500m": self._km_within(X),
            }
            for c, v in vals.items():
                out[c][ok] = v
        return out

    def _nearest_m(self, min_cls, X):
        tree, _ = self._tree(min_cls)
        if tree is None:
            return np.full(len(X), NO_ROAD_M)
        d, _ = tree.query(X, k=1)
        return np.minimum(d[:, 0] * EARTH_M, NO_ROAD_M)

    def _nearest_class(self, X):
        tree, idx = self._tree(0)
        if tree is None:
            return np.full(len(X), -1.0)
        _, nn = tree.query(X, k=1)
        return self.cls[idx[nn[:, 0]]].astype(float)

    def _km_within(self, X):
        tree, _ = self._tree(0)
        if tree is None:
            return np.zeros(len(X))
        counts = tree.query_radius(X, r=KM_RADIUS_M / EARTH_M, count_only=True)
        return counts * POINT_SPACING_M / 1000.0


@lru_cache(maxsize=4)
def _load_cached(abs_path):
    with np.load(abs_path) as z:
        return RoadIndex(z["lat"], z["lon"], z["cls"])


def load_index(path):
    return _load_cached(os.path.abspath(path))

"""Geospatial primitives: haversine, geohash, radius cell covering, multi-level geo index.

Production equivalent: PostGIS `ST_DWithin` on a GiST index for the exact query, and the
same geohash/H3 cells as Redis cache keys. This module is dependency-free so the
algorithm can be tested and ported to Rust 1:1.
"""

from __future__ import annotations

import math
from collections import defaultdict

EARTH_R_KM = 6371.0088
KM_PER_DEG_LAT = 111.32
_B32 = "0123456789bcdefghjkmnpqrstuvwxyz"
_DEC = {c: i for i, c in enumerate(_B32)}


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi, dl = p2 - p1, math.radians(lng2 - lng1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_R_KM * math.asin(min(1.0, math.sqrt(a)))


def encode(lat: float, lng: float, precision: int = 7) -> str:
    lat_lo, lat_hi, lng_lo, lng_hi = -90.0, 90.0, -180.0, 180.0
    out, ch, bits, even = [], 0, 0, True
    while len(out) < precision:
        if even:
            mid = (lng_lo + lng_hi) / 2
            if lng >= mid:
                ch, lng_lo = (ch << 1) | 1, mid
            else:
                ch, lng_hi = ch << 1, mid
        else:
            mid = (lat_lo + lat_hi) / 2
            if lat >= mid:
                ch, lat_lo = (ch << 1) | 1, mid
            else:
                ch, lat_hi = ch << 1, mid
        even = not even
        bits += 1
        if bits == 5:
            out.append(_B32[ch])
            ch, bits = 0, 0
    return "".join(out)


def bbox(gh: str) -> tuple[float, float, float, float]:
    """(lat_min, lat_max, lng_min, lng_max) of a geohash cell."""
    lat_lo, lat_hi, lng_lo, lng_hi = -90.0, 90.0, -180.0, 180.0
    even = True
    for c in gh:
        v = _DEC[c]
        for shift in range(4, -1, -1):
            bit = (v >> shift) & 1
            if even:
                mid = (lng_lo + lng_hi) / 2
                lng_lo, lng_hi = (mid, lng_hi) if bit else (lng_lo, mid)
            else:
                mid = (lat_lo + lat_hi) / 2
                lat_lo, lat_hi = (mid, lat_hi) if bit else (lat_lo, mid)
            even = not even
    return lat_lo, lat_hi, lng_lo, lng_hi


def center(gh: str) -> tuple[float, float]:
    a, b, c, d = bbox(gh)
    return (a + b) / 2, (c + d) / 2


def cell_dims_deg(precision: int) -> tuple[float, float]:
    total = 5 * precision
    return 180.0 / 2 ** (total // 2), 360.0 / 2 ** ((total + 1) // 2)


def cell_half_diagonal_km(precision: int, lat: float = 20.0) -> float:
    h, w = cell_dims_deg(precision)
    return 0.5 * math.hypot(h * KM_PER_DEG_LAT, w * KM_PER_DEG_LAT * math.cos(math.radians(lat)))


def _min_dist_to_box(lat: float, lng: float, box) -> float:
    la0, la1, lo0, lo1 = box
    return haversine_km(lat, lng, min(max(lat, la0), la1), min(max(lng, lo0), lo1))


def cover(lat: float, lng: float, r_km: float, precision: int) -> set[str]:
    """All geohash cells of `precision` that intersect the circle (lat, lng, r_km)."""
    dh, dw = cell_dims_deg(precision)
    dlat = r_km / KM_PER_DEG_LAT
    dlng = r_km / (KM_PER_DEG_LAT * max(0.01, math.cos(math.radians(lat))))
    iy0 = math.floor((max(-90.0, lat - dlat) + 90) / dh)
    iy1 = math.floor((min(89.999999, lat + dlat) + 90) / dh)
    ix0, ix1 = math.floor((lng - dlng + 180) / dw), math.floor((lng + dlng + 180) / dw)
    cells = set()
    for iy in range(iy0, iy1 + 1):
        cy = -90 + (iy + 0.5) * dh
        for ix in range(ix0, ix1 + 1):
            cx = ((-180 + (ix + 0.5) * dw + 180) % 360) - 180
            gh = encode(cy, cx, precision)
            if _min_dist_to_box(lat, lng, bbox(gh)) <= r_km:
                cells.add(gh)
    return cells


LEVELS = (3, 4, 5, 6, 7)


def precision_for_radius(r_km: float, lat: float = 20.0, max_cells: int = 40) -> int:
    """Finest indexed precision whose covering stays under `max_cells` cells."""
    for p in sorted(LEVELS, reverse=True):
        h, w = cell_dims_deg(p)
        hk, wk = h * KM_PER_DEG_LAT, w * KM_PER_DEG_LAT * math.cos(math.radians(lat))
        if (2 * r_km / hk + 1) * (2 * r_km / wk + 1) <= max_cells:
            return p
    return LEVELS[0]


class GeoIndex:
    """Multi-resolution geohash index: every point is stored at precisions 3..7 (prefixes of one hash)."""

    def __init__(self):
        self.cells: dict[int, dict[str, set[str]]] = {p: defaultdict(set) for p in LEVELS}
        self.pos: dict[str, tuple[float, float]] = {}

    def __len__(self):
        return len(self.pos)

    def add(self, item_id: str, lat: float, lng: float):
        self.remove(item_id)
        gh = encode(lat, lng, max(LEVELS))
        for p in LEVELS:
            self.cells[p][gh[:p]].add(item_id)
        self.pos[item_id] = (lat, lng)

    def remove(self, item_id: str):
        if item_id not in self.pos:
            return
        gh = encode(*self.pos.pop(item_id), max(LEVELS))
        for p in LEVELS:
            bucket = self.cells[p].get(gh[:p])
            if bucket:
                bucket.discard(item_id)
                if not bucket:
                    del self.cells[p][gh[:p]]

    def query(self, lat: float, lng: float, r_km: float) -> list[tuple[str, float]]:
        """Exact radius query: cell covering (coarse filter) then haversine (exact). Sorted by distance."""
        p = precision_for_radius(r_km, lat)
        hits = []
        for c in cover(lat, lng, r_km, p):
            for item in self.cells[p].get(c, ()):
                d = haversine_km(lat, lng, *self.pos[item])
                if d <= r_km:
                    hits.append((item, d))
        hits.sort(key=lambda t: t[1])
        return hits

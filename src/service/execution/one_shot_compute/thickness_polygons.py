"""Small deterministic convex-polygon operations for thickness coverage masks."""
from __future__ import annotations

import numpy as np


def signed_area(polygon) -> float:
    p = np.asarray(polygon, dtype=float)
    if p.ndim != 2 or p.shape[1] != 2 or len(p) < 3:
        return 0.0
    return float(0.5 * np.sum(p[:, 0] * np.roll(p[:, 1], -1) - p[:, 1] * np.roll(p[:, 0], -1)))


def polygon_area(polygon) -> float:
    return abs(signed_area(polygon))


def _clean(points, eps):
    if not points:
        return np.empty((0, 2), dtype=float)
    out = []
    for q in points:
        q = np.asarray(q, dtype=float)
        if not out or np.linalg.norm(q - out[-1]) > eps:
            out.append(q)
    if len(out) > 1 and np.linalg.norm(out[0] - out[-1]) <= eps:
        out.pop()
    p = np.asarray(out, dtype=float).reshape((-1, 2))
    if len(p) < 3 or polygon_area(p) <= eps * eps:
        return np.empty((0, 2), dtype=float)
    return p


def _ccw(poly):
    p = np.asarray(poly, dtype=float)
    return p if signed_area(p) >= 0 else p[::-1].copy()


def _halfspace(poly, a, b, eps, keep_inside=True):
    """Clip polygon against the directed edge a->b's left (or right) side."""
    p = np.asarray(poly, dtype=float)
    if len(p) < 3:
        return np.empty((0, 2), dtype=float)
    edge = b - a
    def side(x): return edge[0] * (x[1] - a[1]) - edge[1] * (x[0] - a[0])
    def inside(x):
        val = side(x)
        return val >= -eps if keep_inside else val <= eps
    result = []
    prev = p[-1]; prev_in = inside(prev); sp = side(prev)
    for cur in p:
        cur_in = inside(cur); sc = side(cur)
        if prev_in != cur_in:
            den = sp - sc
            if abs(den) > np.finfo(float).eps:
                t = float(np.clip(sp / den, 0.0, 1.0))
                result.append(prev + t * (cur - prev))
        if cur_in:
            result.append(cur)
        prev, prev_in, sp = cur, cur_in, sc
    return _clean(result, eps)


def intersect_convex(subject, clip, epsilon=1e-10):
    """Return the positive-area intersection of two convex polygons."""
    eps = max(0.0, float(epsilon))
    s = _clean(list(np.asarray(subject, dtype=float)), eps)
    c = _clean(list(np.asarray(clip, dtype=float)), eps)
    if len(s) < 3 or len(c) < 3:
        return np.empty((0, 2), dtype=float)
    c = _ccw(c)
    for i in range(len(c)):
        s = _halfspace(s, c[i], c[(i + 1) % len(c)], eps, True)
        if len(s) == 0:
            break
    return s


def subtract_convex(subject, clip, epsilon=1e-10):
    """Return disjoint convex pieces of subject outside clip.

    The clip polygon's successive exterior halfspaces partition the removed
    intersection without introducing finite-width boundary strips.
    """
    eps = max(0.0, float(epsilon))
    remaining = _clean(list(np.asarray(subject, dtype=float)), eps)
    c = _clean(list(np.asarray(clip, dtype=float)), eps)
    if len(remaining) == 0:
        return []
    if len(c) < 3:
        return [remaining]
    c = _ccw(c)
    output = []
    for i in range(len(c)):
        a, b = c[i], c[(i + 1) % len(c)]
        outside = _halfspace(remaining, a, b, eps, False)
        if len(outside):
            output.append(outside)
        remaining = _halfspace(remaining, a, b, eps, True)
        if len(remaining) == 0:
            break
    return output

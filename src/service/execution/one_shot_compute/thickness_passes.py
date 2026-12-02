"""Recover acquisition-order sweep passes from the geometry of ordered samples."""

from math import cos, isfinite, radians

import numpy as np

_COS_30 = cos(radians(30))


def _axis(vector):
    length = np.linalg.norm(vector)
    return (vector / length if length else None), length


def _aligned(a, b):
    return a is not None and b is not None and a @ b >= _COS_30


def _checkpoint(cancel):
    if cancel is not None and cancel():
        raise InterruptedError("sweep segmentation cancelled")


def detect_passes(xyz, step, row_spacing, *, cancel=None):
    """Return pass tuples of row indexes and diagnostics.

    A None separator marks an unproved transition. No strip may be constructed
    across it. Verified same-pass gaps keep their original index discontinuity.
    """
    if not all(isfinite(value) and value > 0 for value in (step, row_spacing)):
        raise ValueError("步距与扫线间距必须为有效正数。")
    points = np.asarray([p if p is not None else (np.nan,) * 3 for p in xyz], dtype=float).reshape(-1, 3)
    valid = np.isfinite(points).all(axis=1)
    lo, hi = .7 * step, 1.3 * step
    passes, current, notes = [], [], []
    tangent = None
    stable_steps = consecutive = 0

    def finish(*, unproved=False):
        nonlocal current, tangent, stable_steps, consecutive
        if current and stable_steps >= 2:
            passes.append(tuple(current))
        elif current:
            notes.append(f"采集序号 {current[0] + 1}–{current[-1] + 1} · 稳定扫线证据不足")
            unproved = True
        if unproved and (not passes or passes[-1] is not None):
            passes.append(None)
        current, tangent = [], None
        stable_steps = consecutive = 0

    def next_axis(index):
        if index + 1 >= len(points) or not valid[index + 1]:
            return None
        axis, distance = _axis(points[index + 1] - points[index])
        return axis if lo <= distance <= hi else None

    def same_run(index, *, gap_length=0):
        if stable_steps < 2:
            return False
        axis, span = _axis(points[index] - points[current[-1]])
        if not _aligned(tangent, axis) or not _aligned(axis, next_axis(index)):
            return False
        lateral = np.linalg.norm(points[index] - points[current[-1]] - span * (axis @ tangent) * tangent)
        if gap_length and span < lo * (gap_length + 1):
            return False
        return lateral <= .3 * min(step, row_spacing)

    index = 0
    while index < len(points):
        _checkpoint(cancel)
        if not valid[index]:
            start = index
            while index < len(points) and not valid[index]:
                index += 1
            if index < len(points) and current and same_run(index, gap_length=index - start):
                notes.append(f"采集序号 {start + 1}–{index} · 坐标缺口，保留同一趟")
                current.append(index)
                consecutive = 0
                index += 1
            else:
                notes.append(f"采集序号 {start + 1}–{index} · 坐标缺口，行归属未定")
                finish(unproved=True)
            continue
        if not current:
            current.append(index)
            index += 1
            continue
        axis, length = _axis(points[index] - points[current[-1]])
        if length < lo:
            notes.append(f"采集序号 {index + 1} · 短边或重复点")
            current.append(index)
            consecutive = 0
        elif length > hi and same_run(index):
            notes.append(f"采集序号 {index + 1} · 同趟超步距断点")
            current.append(index)
            consecutive = 0
        elif length > hi or (tangent is not None and not _aligned(tangent, axis)):
            finish()
            current.append(index)
        else:
            current.append(index)
            tangent = axis
            consecutive += 1
            stable_steps = max(consecutive, stable_steps)
        index += 1
    finish()
    while passes and passes[-1] is None:
        passes.pop()
    return tuple(passes), tuple(notes)


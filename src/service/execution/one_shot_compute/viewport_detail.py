"""Extract complete source triangles for an explicitly requested display region."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class DetailBudget:
    max_faces: int = 150_000
    max_points: int = 250_000
    max_bytes: int = 96 * 1024**2
    chunk_faces: int = 16_384

    def __post_init__(self) -> None:
        if any(type(limit) is not int or limit <= 0 for limit in (
            self.max_faces, self.max_points, self.max_bytes, self.chunk_faces,
        )):
            raise ValueError("detail limits must be positive integers")


@dataclass(frozen=True)
class DetailGeometry:
    state: str
    halo_bounds: tuple[float, ...]
    points: Any = None
    faces: Any = None
    actual_bounds: tuple[float, ...] | None = None


def extract_detail(mesh: Any, query_bounds: tuple[float, ...], halo: float, *,
                   budget: DetailBudget = DetailBudget(), cancelled: Callable[[], bool],
                   is_current: Callable[[], bool] = lambda: True) -> DetailGeometry:
    """Two passes over a pinned mesh, preserving the coordinates of every selected face."""
    import numpy as np

    bounds = np.asarray(query_bounds, dtype=float)
    if (bounds.shape != (6,) or not np.isfinite(bounds).all() or
            (bounds[::2] >= bounds[1::2]).any() or not np.isfinite(halo) or halo < 0):
        raise ValueError("expected finite increasing min/max pairs and a nonnegative halo")
    lower, upper = bounds[::2] - halo, bounds[1::2] + halo
    if not (np.isfinite(lower).all() and np.isfinite(upper).all()):
        raise ValueError("expanded bounds must be finite")
    halo_bounds = tuple(np.column_stack((lower, upper)).ravel().tolist())
    vertices, faces = mesh.vertices, mesh.faces
    chunk = budget.chunk_faces

    def candidate_faces(start: int):
        face_chunk = faces[start:start + chunk]
        triangles = vertices[face_chunk]
        mask = ((triangles.min(axis=1) <= upper) & (triangles.max(axis=1) >= lower)).all(axis=1)
        return face_chunk[mask]

    def interrupted() -> str | None:
        return "CANCELLED" if cancelled() else "STALE" if not is_current() else None

    count = 0
    # Include input gather scratch, index remapping and necessary VTK copies.
    scratch = min(chunk, len(faces)) * 192
    if scratch > budget.max_bytes:
        return DetailGeometry("OVER_BUDGET", halo_bounds)
    for start in range(0, len(faces), chunk):
        if state := interrupted():
            return DetailGeometry(state, halo_bounds)
        count += len(candidate_faces(start))
        if (count > budget.max_faces or count * 3 > budget.max_points or
                scratch + count * 3 * 128 > budget.max_bytes):
            return DetailGeometry("OVER_BUDGET", halo_bounds)
    if state := interrupted():
        return DetailGeometry(state, halo_bounds)
    if count == 0:
        return DetailGeometry("EMPTY", halo_bounds)

    selected = np.empty((count, 3), dtype=np.int64)
    offset = 0
    for start in range(0, len(faces), chunk):
        if state := interrupted():
            return DetailGeometry(state, halo_bounds)
        candidates = candidate_faces(start)
        end = offset + len(candidates)
        if end > count:
            return DetailGeometry("STALE", halo_bounds)
        selected[offset:end] = candidates
        offset = end
    if offset != count:
        return DetailGeometry("STALE", halo_bounds)
    selected_ids, indices = np.unique(selected.ravel(), return_inverse=True)
    if state := interrupted():
        return DetailGeometry(state, halo_bounds)
    points = np.asarray(vertices[selected_ids], dtype=np.float64)
    if not np.isfinite(points).all():
        return DetailGeometry("FAILED", halo_bounds)
    actual = tuple(np.column_stack((points.min(axis=0), points.max(axis=0))).ravel().tolist())
    return DetailGeometry("READY", halo_bounds, points, indices.reshape(-1, 3), actual)

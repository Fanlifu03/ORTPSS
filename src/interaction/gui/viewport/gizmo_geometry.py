"""Pure numerical geometry helpers for the viewport gizmo."""
from __future__ import annotations

import math
from typing import Any


def mat_translate(delta: Any) -> Any:
    import numpy as np
    matrix = np.eye(4)
    matrix[:3, 3] = np.asarray(delta, dtype=np.float64)
    return matrix


def mat_rotate_about(axis: Any, angle: float, pivot: Any) -> Any:
    import numpy as np
    direction = np.asarray(axis, dtype=np.float64)
    direction = direction / np.linalg.norm(direction)
    pivot = np.asarray(pivot, dtype=np.float64)
    x, y, z = direction
    skew = np.array([[0.0, -z, y], [z, 0.0, -x], [-y, x, 0.0]])
    rotation = np.eye(3) + math.sin(angle) * skew + (1.0 - math.cos(angle)) * (skew @ skew)
    matrix = np.eye(4)
    matrix[:3, :3] = rotation
    return mat_translate(pivot) @ matrix @ mat_translate(-pivot)


def axis_basis(axis: Any) -> tuple[Any, Any]:
    import numpy as np
    direction = np.asarray(axis, dtype=np.float64)
    direction = direction / np.linalg.norm(direction)
    reference = np.array([1.0, 0.0, 0.0]) if abs(direction[0]) < 0.9 else np.array([0.0, 1.0, 0.0])
    u = np.cross(direction, reference)
    u = u / np.linalg.norm(u)
    return u, np.cross(direction, u)


def ring_points(center: Any, axis: Any, radius: float, tube: float,
              n_theta: int = 48, n_phi: int = 10) -> Any:
    import numpy as np
    direction = np.asarray(axis, dtype=np.float64)
    direction = direction / np.linalg.norm(direction)
    u, v = axis_basis(direction)
    center = np.asarray(center, dtype=np.float64)
    theta = np.linspace(0.0, 2.0 * np.pi, n_theta, endpoint=False)
    phi = np.linspace(0.0, 2.0 * np.pi, n_phi, endpoint=False)
    t, p = np.meshgrid(theta, phi, indexing="ij")
    ct, st = np.cos(t)[:, :, None], np.sin(t)[:, :, None]
    cp, sp = np.cos(p)[:, :, None], np.sin(p)[:, :, None]
    radial = ct * u[None, None, :] + st * v[None, None, :]
    points = center[None, None, :] + radius * radial + tube * (cp * radial + sp * direction[None, None, :])
    return points

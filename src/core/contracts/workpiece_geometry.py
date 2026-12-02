"""Original STL coordinates carried by a versioned mesh through pose history."""

from dataclasses import dataclass, replace
from hashlib import sha256

import numpy as np


_KEY = "ortpss_workpiece_geometry"
POSE_TOLERANCE = 1e-8
_DECLARED_SCALES_MM = {"mm": 1., "cm": 10., "m": 1000., "in": 25.4, "inch": 25.4,
                       "inches": 25.4, "µm": .001, "um": .001}


def rigid_matrix(matrix) -> bool:
    linear = matrix[:3, :3]
    return bool(
        matrix.shape == (4, 4) and np.isfinite(matrix).all()
        and np.allclose(matrix[3], (0, 0, 0, 1), rtol=0, atol=POSE_TOLERANCE)
        and np.allclose(linear.T @ linear, np.eye(3), rtol=0, atol=POSE_TOLERANCE)
        and abs(np.linalg.det(linear) - 1) <= POSE_TOLERANCE
    )


@dataclass(frozen=True)
class WorkpieceGeometry:
    frame: str
    topology: str
    pose: tuple[tuple[float, ...], ...]
    trusted: bool
    scale_mm: float | None = None

    def transformed(self, transform):
        old_pose = np.asarray(self.pose)
        pose = transform @ old_pose
        return replace(self, pose=tuple(tuple(float(value) for value in row) for row in pose),
                       trusted=self.trusted and rigid_matrix(transform) and rigid_matrix(pose))


def initialize_geometry(mesh, frame):
    faces = mesh.faces
    digest = sha256(f"{len(mesh.vertices)}:{faces.shape}".encode("ascii"))
    for offset in range(0, len(faces), 65_536):
        section = np.ascontiguousarray(faces[offset:offset + 65_536], dtype="<i8")
        digest.update(memoryview(section).cast("B"))
    unit = mesh.metadata.get("units")
    scale = _DECLARED_SCALES_MM.get(unit.strip().lower()) if isinstance(unit, str) else None
    set_geometry(mesh, WorkpieceGeometry(frame, digest.hexdigest(), tuple(map(tuple, np.eye(4).tolist())), True, scale))


def geometry_for(mesh):
    reference = mesh.metadata.get(_KEY) if hasattr(mesh, "metadata") else None
    return reference if isinstance(reference, WorkpieceGeometry) else None


def set_geometry(mesh, reference):
    if reference is None:
        mesh.metadata.pop(_KEY, None)
    else:
        mesh.metadata[_KEY] = reference


def move_points(points, pose):
    matrix = np.asarray(pose)
    return np.asarray(points) @ matrix[:3, :3].T + matrix[:3, 3]

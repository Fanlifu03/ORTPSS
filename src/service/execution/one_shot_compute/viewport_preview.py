"""Prepare a lighter display mesh without replacing the model's geometry."""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable
from dataclasses import dataclass, replace
from time import perf_counter
from typing import Any

from core.contracts.model_messages import PreviewStatus

_PREVIEW_THRESHOLD = 2_000_000
_MAX_PREVIEW_FACES = 500_000


@dataclass(frozen=True)
class PreviewEvidence:
    input_sha256: str
    build_config_id: str
    state: str
    method: str
    scope: str
    sample_or_roi: str
    units: str
    thresholds: str

    def __post_init__(self) -> None:
        for digest in (self.input_sha256, self.build_config_id):
            if len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
                raise ValueError("quality evidence requires SHA-256 input and build configuration IDs")
        if self.state not in {"CHECKED_WITH_SCOPE", "REJECTED"}:
            raise ValueError("quality evidence must record a checked or rejected result")
        if not all(value.strip() for value in (
            self.method, self.scope, self.sample_or_roi, self.units, self.thresholds,
        )):
            raise ValueError("quality evidence requires method, scope, sample/ROI, units and thresholds")


@dataclass(frozen=True)
class PreviewPolicy:
    """Provisional workstation limits. Release requires verified deployment results."""

    full_face_limit: int = 100_000
    max_input_faces: int = 2_000_000
    max_output_faces: int = 250_000
    max_working_bytes: int = 384 * 1024**2
    divisions: tuple[int, ...] = (64, 32)
    default_release_approved: bool = False
    evidence: tuple[PreviewEvidence, ...] = ()

    def __post_init__(self) -> None:
        limits = (self.full_face_limit, self.max_input_faces, self.max_output_faces, self.max_working_bytes)
        if any(type(value) is not int or value <= 0 for value in limits):
            raise ValueError("preview resource limits must be positive integers")
        if not self.divisions or any(type(value) is not int or not 2 <= value <= 256 for value in self.divisions):
            raise ValueError("invalid quadric clustering divisions")

    def build_config_id(self, vtk_version: str, divisions: int) -> str:
        config = {
            "version": 1, "algorithm": "vtkQuadricClustering", "vtk_version": vtk_version,
            "divisions": divisions, "candidate_order": self.divisions,
            "use_input_points": True, "auto_adjust_divisions": False,
            "max_output_faces": self.max_output_faces, "max_input_faces": self.max_input_faces,
            "max_working_bytes": self.max_working_bytes,
        }
        return hashlib.sha256(json.dumps(config, sort_keys=True).encode("ascii")).hexdigest()

    def assess(self, status: PreviewStatus) -> PreviewStatus:
        matches = [item for item in self.evidence if (
            item.input_sha256 == status.input_sha256 and item.build_config_id == status.build_config_id
        )]
        if status.display_state != "READY" or len(matches) != 1:
            return replace(status, policy_release_state="EXPERIMENTAL", input_quality_state="UNVERIFIED",
                           quality_method=None, quality_scope=None)
        match = matches[0]
        approved = self.default_release_approved and match.state == "CHECKED_WITH_SCOPE"
        return replace(status, policy_release_state="APPROVED_FOR_SCOPE" if approved else "EXPERIMENTAL",
                       input_quality_state=match.state, quality_method=match.method, quality_scope=match.scope)


_DEFAULT_POLICY = PreviewPolicy()


def initial_preview_status(mesh: Any, request_id: str, *, policy: PreviewPolicy | None = None,
                           input_sha256: str | None = None) -> PreviewStatus:
    policy = policy or _DEFAULT_POLICY
    face_count = len(mesh.faces)
    diagnostic = os.environ.get("ORTPSS_FULL_RES_VIEWPORT") == "1"
    if 0 < face_count <= policy.full_face_limit:
        state = "FULL_EXPLICIT_DIAGNOSTIC" if diagnostic else "FULL_SMALL_MODEL"
        reason = ""
    elif diagnostic:
        state, reason = "OVER_BUDGET", "全精度诊断超出视口面数预算。"
    else:
        state, reason = "BUILDING", ""
    return PreviewStatus(request_id, state, input_sha256=input_sha256, reason=reason)


def build_global_preview(mesh: Any, status: PreviewStatus, *, cancelled: Callable[[], bool],
                         policy: PreviewPolicy | None = None) -> tuple[PreviewStatus, Any | None]:
    """Build a bounded experimental proxy and match evidence for the actual branch."""
    policy = policy or _DEFAULT_POLICY
    started = perf_counter()

    def stop(state: str, reason: str) -> tuple[PreviewStatus, None]:
        return replace(status, display_state=state, reason=reason, elapsed_s=perf_counter() - started), None

    if cancelled():
        return stop("CANCELLED", "预览已取消。")
    face_count = len(mesh.faces)
    if face_count <= 0:
        return stop("UNAVAILABLE", "原网格没有三角面。")
    if face_count > policy.max_input_faces:
        return stop("OVER_BUDGET", "当前策略的预览构建输入超出预算。")
    # Include native connectivity, face buffers, dense clustering bins and output.
    estimated = (len(mesh.vertices) * 48 + face_count * 64
                 + max(policy.divisions)**3 * 192 + policy.max_output_faces * 128)
    if estimated > policy.max_working_bytes:
        return stop("OVER_BUDGET", "预览构建估算内存超出预算。")
    try:
        import numpy as np
        from vtkmodules.vtkCommonCore import vtkVersion

        result = _cluster(mesh, policy.divisions, policy.max_output_faces, cancelled)
        if cancelled():
            return stop("CANCELLED", "预览已取消。")
        if result is None:
            return stop("OVER_BUDGET", "候选预览为空或超出显示预算。")
        preview, divisions = result
        if not np.isfinite(preview.points).all():
            return stop("FAILED", "预览坐标包含非有限值。")
        faces = preview.faces.reshape(-1, 4)[:, 1:]
        triangles = preview.points[faces]
        normals = np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0])
        if not np.any(normals != 0):
            return stop("FAILED", "预览三角面全部退化。")
        ready = replace(status, display_state="READY", reason="", output_polys=len(faces),
                        output_points=preview.n_points, elapsed_s=perf_counter() - started,
                        build_config_id=policy.build_config_id(vtkVersion.GetVTKVersion(), divisions))
        return policy.assess(ready), preview
    except ImportError:
        return stop("UNAVAILABLE", "当前运行时缺少预览构建组件。")
    except Exception as exc:
        return stop("FAILED", str(exc))


def build_viewport_preview(mesh: Any) -> Any | None:
    if len(mesh.faces) < _PREVIEW_THRESHOLD or os.environ.get("ORTPSS_FULL_RES_VIEWPORT") == "1":
        return None
    result = _cluster(mesh, (64, 32), _MAX_PREVIEW_FACES, lambda: False)
    return result[0] if result is not None else None


def _cluster(mesh: Any, candidates: tuple[int, ...], max_faces: int,
             cancelled: Callable[[], bool]) -> tuple[Any, int] | None:
    import pyvista as pv
    from vtkmodules.util.numpy_support import numpy_to_vtk, numpy_to_vtkIdTypeArray
    from vtkmodules.vtkCommonCore import vtkPoints
    from vtkmodules.vtkCommonDataModel import vtkCellArray, vtkPolyData
    from vtkmodules.vtkFiltersCore import vtkQuadricClustering

    # Borrow the model arrays for the synchronous filter. The GUI receives only
    # the independent output, with no reference to the full VTK input.
    vertices, faces = mesh.vertices, mesh.faces
    flat_faces = faces.reshape(-1)
    points_data = numpy_to_vtk(vertices, deep=False)
    connectivity = numpy_to_vtkIdTypeArray(flat_faces, deep=False)
    points = vtkPoints()
    points.SetData(points_data)
    cells = vtkCellArray()
    if not cells.SetData(3, connectivity):
        raise ValueError("could not build triangle connectivity for viewport preview")
    full = vtkPolyData()
    full.SetPoints(points)
    full.SetPolys(cells)

    simplifier = vtkQuadricClustering()
    simplifier.SetInputData(full)
    simplifier.AutoAdjustNumberOfDivisionsOff()
    simplifier.UseInputPointsOn()
    for divisions in candidates:
        if cancelled():
            return None
        simplifier.SetNumberOfDivisions(divisions, divisions, divisions)
        simplifier.Update()
        output = simplifier.GetOutput()
        if 0 < output.GetNumberOfPolys() <= max_faces:
            return pv.wrap(output).copy(deep=True), divisions
    return None

from dataclasses import replace
from hashlib import sha256

import numpy as np
import pytest
from vtkmodules.vtkCommonCore import vtkVersion

from service.execution.one_shot_compute.viewport_preview import (
    PreviewEvidence, PreviewPolicy, build_global_preview, initial_preview_status,
)


def test_running_builder_checks_input_digest_and_actual_candidate_configuration(monkeypatch):
    monkeypatch.delenv("ORTPSS_FULL_RES_VIEWPORT", raising=False)
    trimesh = pytest.importorskip("trimesh")
    mesh = trimesh.creation.box()
    vertices, faces = mesh.vertices.copy(), mesh.faces.copy()
    input_digest = sha256(mesh.export(file_type="stl")).hexdigest()
    other_digest = sha256(trimesh.creation.box(extents=(2, 1, 1)).export(file_type="stl")).hexdigest()
    policy = PreviewPolicy(full_face_limit=1, divisions=(8,))
    evidence = PreviewEvidence(
        input_digest, policy.build_config_id(vtkVersion.GetVTKVersion(), 8),
        "CHECKED_WITH_SCOPE", "synthetic test", "box", "all six faces", "STL units", "test only",
    )
    policy = replace(policy, evidence=(evidence,))

    for actual, digest, state in (
        (policy, input_digest, "CHECKED_WITH_SCOPE"),
        (policy, other_digest, "UNVERIFIED"),
        (replace(policy, divisions=(9,)), input_digest, "UNVERIFIED"),
        (policy, None, "UNVERIFIED"),
    ):
        initial = initial_preview_status(mesh, "request", policy=actual, input_sha256=digest)
        assert initial.display_state == "BUILDING"
        ready, output = build_global_preview(mesh, initial, policy=actual, cancelled=lambda: False)
        assert ready.display_state == "READY" and output.n_cells > 0
        assert ready.input_quality_state == state
        assert ready.policy_release_state == "EXPERIMENTAL"

    np.testing.assert_array_equal(mesh.vertices, vertices)
    np.testing.assert_array_equal(mesh.faces, faces)


def test_excessive_diagnostic_or_experimental_input_never_returns_display_geometry(monkeypatch):
    mesh = pytest.importorskip("trimesh").creation.box()
    policy = PreviewPolicy(full_face_limit=1, max_input_faces=2)
    monkeypatch.setenv("ORTPSS_FULL_RES_VIEWPORT", "1")
    assert initial_preview_status(mesh, "request", policy=policy).display_state == "OVER_BUDGET"
    monkeypatch.delenv("ORTPSS_FULL_RES_VIEWPORT")
    initial = initial_preview_status(mesh, "request", policy=policy)
    result, output = build_global_preview(mesh, initial, policy=policy, cancelled=lambda: False)
    assert result.display_state == "OVER_BUDGET" and output is None
    result, output = build_global_preview(mesh, initial, policy=policy, cancelled=lambda: True)
    assert result.display_state == "CANCELLED" and output is None

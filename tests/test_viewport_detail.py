from types import SimpleNamespace
from queue import Queue

import numpy as np
import pytest

from service.execution.one_shot_compute.viewport_detail import DetailBudget, extract_detail


def test_intersection_preserves_complete_source_triangles_and_actual_bounds():
    mesh = SimpleNamespace(
        vertices=np.array([[-4, 0, 0], [4, 0, 0], [0, 2, 0], [9, 0, 0], [10, 0, 0], [9, 2, 0]]),
        faces=np.array([[0, 1, 2], [3, 4, 5]]),
    )
    bounds = (-0.25, .25, -.25, .25, -.25, .25)
    result = extract_detail(mesh, bounds, .5, cancelled=lambda: False)
    assert result.state == "READY"
    assert result.actual_bounds == (-4, 4, 0, 2, 0, 0)
    np.testing.assert_array_equal(result.points[result.faces], mesh.vertices[mesh.faces[:1]])
    assert extract_detail(mesh, bounds, .5, budget=DetailBudget(max_points=2),
                          cancelled=lambda: False).state == "OVER_BUDGET"
    assert extract_detail(mesh, bounds, .5, cancelled=lambda: True).state == "CANCELLED"
    assert extract_detail(mesh, bounds, .5, cancelled=lambda: False,
                          is_current=lambda: False).state == "STALE"


def test_service_detail_after_baked_pose_rejects_unmatched_transform(tmp_path):
    pytest.importorskip("pyvista")
    trimesh = pytest.importorskip("trimesh")
    from core.contracts.model_messages import DetailUpdated, ModelUpdated, transform_id
    from main import build_app_context

    app = build_app_context(max_workers=2)
    results = Queue()
    app.display.set_sink(results.put)

    def next_result(message_type):
        for _ in range(30):
            result = results.get(timeout=5)
            if isinstance(result, message_type):
                return result
        raise AssertionError(f"Missing {message_type.__name__}")

    try:
        path = tmp_path / "detail.stl"
        trimesh.creation.box().export(path)
        assert app.svc.receive_signal("import", "stl_import", path=str(path))
        original = next_result(ModelUpdated)
        while app.svc.task_status("import")["status"] != "succeeded":
            results.get(timeout=5)
        pose = trimesh.transformations.rotation_matrix(np.pi / 2, (0, 0, 1), point=(2, 1, 0))
        pose[:3, 3] += [10, 0, 0]
        assert app.svc.receive_signal("pose", "model_transform", block_name=original.block,
                                      matrix=pose.ravel().tolist())
        model = next_result(ModelUpdated)
        while app.svc.task_status("pose")["status"] != "succeeded":
            results.get(timeout=5)
        assert model.workpiece_frame_id == original.workpiece_frame_id
        assert model.baked_transform_id == transform_id(tuple(pose.ravel()))
        query = tuple(np.column_stack(model.mesh.bounds).ravel())
        options = dict(block_name=model.block, version=model.version, frame_id=model.workpiece_frame_id,
                       query=query, halo=.1)
        assert app.svc.receive_signal("old", "viewport_detail", baked_id=original.baked_transform_id, **options)
        assert next_result(DetailUpdated).state == "STALE"
        assert app.svc.receive_signal("current", "viewport_detail", baked_id=model.baked_transform_id, **options)
        detail = next_result(DetailUpdated)
        assert detail.state == "READY"
        assert detail.viewport_mesh.n_cells == len(model.mesh.faces)
        np.testing.assert_allclose(detail.actual_bounds, query)
    finally:
        app.display.set_sink(None)
        app.throttle.stop()
        app.svc.stop()
        app.log_svc.close()

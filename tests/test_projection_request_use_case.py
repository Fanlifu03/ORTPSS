from business.projection_request_use_case import ProjectionRequestUseCase
from core.contracts.model_messages import SurfaceProjectionUpdated
from core.contracts.ui_messages import UiCommand


def command(payload=None):
    return UiCommand(1, "req", "defect.project", "project", ui_generation=2,
                     payload=payload or {"block": "b", "mesh_revision": 7,
                                         "workpiece_frame_id": "frame", "scene": {"big": "scene"}})


def result(**overrides):
    values = dict(request_id="req", task_id="task", project_id="project", ui_generation=999,
                  block="b", mesh_revision=7, workpiece_frame_id="frame", result={})
    values.update(overrides)
    return SurfaceProjectionUpdated(**values)


def test_tracks_small_identity_accepts_generation_outside_use_case():
    case = ProjectionRequestUseCase()
    assert case.track_command(command())
    case.correlate_task("req", "task")
    assert case.accept_result(result()).status == "accepted"


def test_rejects_revision_and_frame_mismatch():
    case = ProjectionRequestUseCase()
    case.track_command(command())
    assert case.accept_result(result(mesh_revision=8)).status == "stale"
    assert case.accept_result(result(workpiece_frame_id="old-frame")).status == "stale"


def test_cancel_payload_uses_correlated_task_and_late_result_is_stale():
    case = ProjectionRequestUseCase()
    case.track_command(command())
    assert case.correlate_task("req", "task")
    assert case.cancel_payload("req") == {"task_id": "task"}
    assert case.accept_result(result()).status == "stale"

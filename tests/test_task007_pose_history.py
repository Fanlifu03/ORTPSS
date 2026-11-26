import numpy as np
import pytest
import trimesh
from time import monotonic, sleep
from types import SimpleNamespace

from core.dynamic_memory.block.dynamic_memory_block import DynamicMemoryBlock
from core.dynamic_memory.manager.dynamic_memory_manager import DynamicMemoryManager
from core.contracts.ui_messages import (
    POSE_PLAYBACK_ACTION, POSE_RECEIPT_ACK, POSE_RECEIPT_QUERY, POSE_REDO_ACTION,
    POSE_SESSION_CLOSE, POSE_UNDO_ACTION,
)
from main import build_app_context
from service.execution.one_shot_compute.model_transform_module import ModelTransformModule
from service.execution.one_shot_compute.pca_lib import compute_pca
from service.execution.one_shot_compute.stl_import_module import block_name_for


def _module(budget=64 * 1024 * 1024):
    mesh = trimesh.creation.box()
    block = DynamicMemoryBlock("pose-v12")
    block.set_many({"source": "pose.stl", "pca": compute_pca(mesh), "mesh": mesh,
                    "workpiece_frame_id": "frame-1"})
    manager = DynamicMemoryManager()
    manager._blocks[block.name] = block
    manager.grant_permit("test")
    module = ModelTransformModule(thread_processor=SimpleNamespace(has_permit=lambda _: True),
                                  dynamic_memory_manager=manager)
    module._pose_history._snapshot_budget_bytes = budget
    return module, block


def _move(module, block, op_id, x):
    transform = np.eye(4)
    transform[0, 3] = x
    module._transform_job("test", block.name, transform.ravel().tolist(),
                          pose_operation_id=op_id)


def _play(module, block, op_id, direction):
    module._transform_job("test", block.name, None,
                          history_playback={"pose_operation_id": op_id, "direction": direction},
                          expected_version=block.version, expected_workpiece_frame_id="frame-1")


def test_global_playback_restores_pose_and_full_menu_branch_for_p_q():
    module, block = _module()
    start = block.get("mesh").vertices.copy()
    _move(module, block, "P", 3)
    _move(module, block, "Q", 7)
    assert np.isclose(block.get("mesh").vertices[:, 0].mean(), 10)

    _play(module, block, "Q", "undo")
    assert np.allclose(block.get("mesh").vertices[:, 0], start[:, 0] + 3)
    flags = module.history_flags(block.name)
    assert flags == {"can_undo": True, "can_redo": True, "version": block.version}
    _play(module, block, "P", "undo")
    _assert_pose(module, block, 0, ["P", "Q"], 0)
    _play(module, block, "P", "redo")

    _play(module, block, "Q", "redo")
    assert np.allclose(block.get("mesh").vertices[:, 0], start[:, 0] + 10)
    assert module.history_flags(block.name)["can_undo"]


def _menu(module, block, action, operation_id):
    module._transform_job("test", block.name, None, history_action=action,
                          pose_operation_id=operation_id)


def _assert_pose(module, block, x, ids, cursor):
    assert block.get("mesh").centroid[0] == pytest.approx(x)
    assert block.get("pca")["center"][0] == pytest.approx(x)
    menu = module._pose_history.menu_snapshot(block, block.version)
    assert menu["ordered_ids"] == ids
    assert menu["cursor"] == cursor
    assert module.history_flags(block.name) == {
        "can_undo": cursor > 0, "can_redo": cursor < len(ids), "version": block.version,
    }


def test_global_playback_restores_displaced_branch_after_independent_undo():
    module, block = _module()
    _move(module, block, "P", 3)
    _menu(module, block, POSE_UNDO_ACTION, "U")
    _move(module, block, "Q", 7)
    _assert_pose(module, block, 7, ["Q"], 1)
    _play(module, block, "Q", "undo")
    _assert_pose(module, block, 0, ["Q"], 0)
    _play(module, block, "U", "undo")
    _assert_pose(module, block, 3, ["P"], 1)
    _play(module, block, "U", "redo")
    _assert_pose(module, block, 0, ["P"], 0)
    _play(module, block, "Q", "redo")
    _assert_pose(module, block, 7, ["Q"], 1)


def test_global_undo_of_independent_redo_restores_only_original_redo_tail():
    module, block = _module()
    _move(module, block, "P", 3)
    _menu(module, block, POSE_UNDO_ACTION, "U")
    _menu(module, block, POSE_REDO_ACTION, "R")
    _move(module, block, "Q", 7)
    _play(module, block, "Q", "undo")
    _assert_pose(module, block, 3, ["P", "Q"], 1)
    _play(module, block, "R", "undo")
    _assert_pose(module, block, 0, ["P"], 0)
    _menu(module, block, POSE_REDO_ACTION, "R2")
    _assert_pose(module, block, 3, ["P"], 1)


@pytest.mark.parametrize("collapse_axis", [False, True])
def test_exact_snapshot_budget_fallback_for_unsafe_transform(collapse_axis):
    module, block = _module(budget=0)
    transform = np.eye(4)
    if collapse_axis:
        transform[0, 0] = 0.0
    else:
        transform[0, 3] = 1_000_000
    receipts = []
    module._transform_job("test", block.name, transform.ravel().tolist(),
                          pose_operation_id="singular-op", on_pose_commit=receipts.append)
    assert block.version == 2
    assert receipts[0]["committed"] and receipts[0]["effect"]
    assert not receipts[0]["reversible"]
    assert receipts[0]["reason"] == "snapshot_budget_exceeded"
    assert module._pose_history.snapshot_for(block, "singular-op", "undo") is None
    assert block.get("pca")["center"][0] == (0 if collapse_axis else 1_000_000)


@pytest.mark.parametrize("collapse_axis", [False, True])
def test_exact_snapshots_restore_unsafe_transform_when_budget_allows(collapse_axis):
    module, block = _module()
    original = block.get("mesh").vertices.copy()
    transform = np.eye(4)
    original_center = block.get("pca")["center"].copy()
    if collapse_axis:
        transform[0, 0] = 0.0
    else:
        transform[0, 3] = 1_000_000
    receipts = []
    module._transform_job("test", block.name, transform.ravel().tolist(),
                          pose_operation_id="singular-op", on_pose_commit=receipts.append)
    assert receipts[0]["reversible"]
    committed = block.get("mesh").vertices.copy()
    committed_center = block.get("pca")["center"].copy()
    _play(module, block, "singular-op", "undo")
    assert np.array_equal(block.get("mesh").vertices, original)
    assert np.array_equal(block.get("pca")["center"], original_center)
    _play(module, block, "singular-op", "redo")
    assert np.array_equal(block.get("mesh").vertices, committed)
    assert np.array_equal(block.get("pca")["center"], committed_center)


def test_playback_receipt_survives_task_eviction_and_duplicate_delivery(tmp_path):
    context = build_app_context(max_workers=2)
    service = context.svc
    session = "workbench-history-receipt-test"

    def wait_task(task_id):
        deadline = monotonic() + 6
        while monotonic() < deadline:
            row = service.task_status(task_id)
            if row and row["status"] not in ("queued", "running"):
                assert row["status"] == "succeeded", row
                return row
            sleep(.01)
        pytest.fail(f"{task_id} did not finish")

    def control(action, number=None):
        replies = []
        assert service.receive_signal("control", action, history_session=session,
                                      operation_number=number, on_result=replies.append)
        return replies[0]

    try:
        path = tmp_path / "test.stl"
        trimesh.creation.box().export(path)
        assert service.receive_signal("load", "stl_import", path=str(path))
        wait_task("load")
        block = context.mm.dynamic_memory.get_block(block_name_for(str(path)))
        start = block.get("mesh").vertices.copy()
        target = dict(block_name=block.name, history_session=session,
                      expected_workpiece_frame_id=block.get("workpiece_frame_id"))
        transform = np.eye(4)
        transform[0, 3] = 1_000_000
        assert service.receive_signal("transform", "model_transform", **target, operation_number=1,
                                      expected_version=block.version, matrix=transform.ravel().tolist())
        assert wait_task("transform")["pose_receipt"]["reversible"]
        parameters = dict(**target, operation_number=2, expected_version=block.version,
                          history_playback={"pose_operation_id": f"{session}:1", "direction": "undo"})
        assert service.receive_signal("undo", POSE_PLAYBACK_ACTION, **parameters)
        wait_task("undo")
        version = block.version
        for index in range(270):
            assert service.receive_signal(f"config-{index}", "config_apply", config={})
        assert service.task_status("undo") is None
        assert service.task_count() <= 256
        receipt = control(POSE_RECEIPT_QUERY, 2)
        assert receipt["pose_receipt"]["committed"] and receipt["pose_receipt"]["version"] == version
        duplicates = []
        assert service.receive_signal("replayed", POSE_PLAYBACK_ACTION, **parameters, on_pose_status=duplicates.append)
        assert duplicates == [receipt]
        assert service.task_status("replayed") is None
        conflicting = {**parameters, "history_playback": {**parameters["history_playback"], "direction": "redo"}}
        assert not service.receive_signal("conflicting", POSE_PLAYBACK_ACTION, **conflicting)
        assert block.version == version
        assert np.array_equal(block.get("mesh").vertices, start)

        assert control(POSE_RECEIPT_ACK, 2) == control(POSE_RECEIPT_ACK, 2) == {"pose_receipt_status": "retired"}
        assert control(POSE_RECEIPT_QUERY, 2)["pose_receipt"] is None
        assert not service.receive_signal("retired", POSE_PLAYBACK_ACTION, **parameters)
        assert control(POSE_SESSION_CLOSE) == {"pose_receipt_status": "closed"}
        assert control(POSE_RECEIPT_QUERY, 1)["pose_receipt_status"] == "closed"
        assert service._model_transform._pose_history.operation_state(block, f"{session}:1") is None
    finally:
        context.throttle.stop()
        service.stop()
        context.log_svc.close()

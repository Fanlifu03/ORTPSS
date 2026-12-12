"""P4 model content receipts remain addressable after ordinary task eviction."""

from time import monotonic, sleep

import trimesh

from core.contracts.ui_messages import (
    POSE_PLAYBACK_ACTION, POSE_RECEIPT_ACK, POSE_RECEIPT_QUERY, POSE_SESSION_CLOSE,
)
from main import build_app_context
from service.execution.one_shot_compute.stl_import_module import block_name_for


def test_model_content_receipt_survives_270_ordinary_tasks_and_duplicate_delivery(tmp_path):
    context = build_app_context(max_workers=2)
    service = context.svc
    session = "task007-p4-receipt-eviction"

    def wait_task(task_id):
        deadline = monotonic() + 10
        while monotonic() < deadline:
            row = service.task_status(task_id)
            if row and row["status"] not in ("queued", "running"):
                assert row["status"] == "succeeded", row
                return row
            sleep(.01)
        raise AssertionError(f"{task_id} did not finish")

    def query(number):
        replies = []
        assert service.receive_signal("query", POSE_RECEIPT_QUERY, history_session=session,
                                      operation_number=number, on_result=replies.append)
        return replies[0]

    def control(action, number=None):
        replies = []
        assert service.receive_signal("control", action, history_session=session,
                                      operation_number=number, on_result=replies.append)
        return replies[0]

    try:
        path = tmp_path / "receipt-part.stl"
        trimesh.creation.box().export(path)
        assert service.receive_signal("import", "stl_import", path=str(path))
        wait_task("import")
        block = context.mm.dynamic_memory.get_block(block_name_for(str(path)))
        original_mesh = block.get("mesh")
        original_version = block.version

        after = trimesh.creation.box(extents=(4, 5, 6))
        after.export(path)
        assert service.receive_signal("overwrite", "stl_import", path=str(path),
                                     history_session=session, operation_number=1)
        wait_task("overwrite")
        assert block.version == original_version + 1
        committed_mesh = block.get("mesh")

        parameters = dict(block_name=block.name, history_session=session, operation_number=2,
                          expected_version=block.version,
                          expected_workpiece_frame_id=block.get("workpiece_frame_id"),
                          history_playback={"pose_operation_id": f"model:{session}:1",
                                            "direction": "undo"})
        accepted = service.receive_signal("restore-old", POSE_PLAYBACK_ACTION, **parameters)
        assert accepted
        wait_task("restore-old")
        assert block.get("mesh") is original_mesh
        receipt_version = block.version

        # Let the ordinary-task registry evict the completed child task.
        for index in range(270):
            assert service.receive_signal(f"ordinary-{index}", "config_apply", config={})
        assert service.task_status("restore-old") is None
        assert service.task_count() <= 256

        receipt = query(2)
        assert receipt["pose_receipt_status"] == "duplicate", receipt
        child = receipt["pose_receipt"]
        assert child["committed"] and child["present"] and child["version"] == receipt_version

        duplicate = []
        assert service.receive_signal("restore-old-again", POSE_PLAYBACK_ACTION, **parameters,
                                      on_pose_status=duplicate.append)
        assert duplicate == [receipt]
        assert service.task_status("restore-old-again") is None
        assert block.version == receipt_version and block.get("mesh") is original_mesh
        assert committed_mesh is not original_mesh

        conflict = {**parameters, "history_playback": {
            **parameters["history_playback"], "direction": "redo",
        }}
        assert not service.receive_signal("conflicting-restore", POSE_PLAYBACK_ACTION, **conflict)
        assert block.version == receipt_version and block.get("mesh") is original_mesh
        acked = control(POSE_RECEIPT_ACK, 2)
        assert acked == {"pose_receipt_status": "retired"}
        retired = query(2)
        assert retired["pose_receipt_status"] == "retired" and retired["pose_receipt"] is None
        assert not service.receive_signal("restore-after-ack", POSE_PLAYBACK_ACTION, **parameters)
        closed = control(POSE_SESSION_CLOSE)
        assert closed == {"pose_receipt_status": "closed"}
        assert not service.receive_signal("restore-after-close", POSE_PLAYBACK_ACTION, **parameters)
        assert query(1)["pose_receipt_status"] == "closed"
        print({"version": block.version, "frame": block.get("workpiece_frame_id"),
               "task_count": service.task_count(), "receipt_status": receipt["pose_receipt_status"],
               "ack_status": acked["pose_receipt_status"], "close_status": closed["pose_receipt_status"]})
    finally:
        context.throttle.stop()
        service.stop()
        context.log_svc.close()

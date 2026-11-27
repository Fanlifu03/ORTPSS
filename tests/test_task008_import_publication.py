"""Confirm import publication and display recovery through the service entry points."""

from time import monotonic, sleep

import pytest
import trimesh

from core.contracts.model_messages import MODEL_DISPLAY_CONTROL, MODEL_DISPLAY_PROTOCOL, ModelDisplayNotice, ModelUpdated
from core.contracts.ui_messages import POSE_RECEIPT_ACK
from core.dynamic_memory.manager.dynamic_memory_manager import DynamicMemoryManager
from core.external_dynamic_memory_manager.external_dynamic_memory_manager import ExternalDynamicMemoryManager
from core.memory_manager.memory_manager import MemoryManager
from service.execution.one_shot_compute.model_memory_budget import GIB, MemorySample
from service.execution.one_shot_compute.stl_import_module import block_name_for
from service.service_manager import ServiceManager


def _control(service, operation, **payload):
    result = {}
    assert service.receive_signal(
        "model-display-control", MODEL_DISPLAY_CONTROL,
        payload={"session": "task008", "operation": operation, **payload}, on_result=result.update,
    )
    return result


@pytest.fixture
def workpiece(tmp_path):
    path = tmp_path / "box.stl"
    trimesh.creation.box().export(path)
    return path


@pytest.fixture
def service():
    dynamic = DynamicMemoryManager()
    memory = MemoryManager(dynamic_memory_manager=dynamic,
                           external_dynamic_memory_manager=ExternalDynamicMemoryManager(dynamic))
    manager = ServiceManager(memory_manager=memory, max_workers=2)
    manager.start()
    try:
        assert _control(manager, "negotiate", protocol=MODEL_DISPLAY_PROTOCOL)["protocol"] == MODEL_DISPLAY_PROTOCOL
        yield manager, dynamic
    finally:
        manager.stop()


def _import(service, path):
    assert service.receive_signal("import", "stl_import", path=str(path), history_session="task008", operation_number=1)
    deadline = monotonic() + 8
    while monotonic() < deadline:
        if (task := service.task_status("import")) and task["status"] in {"succeeded", "failed", "cancelled"}:
            return task
        sleep(.01)
    pytest.fail("STL import did not reach a terminal state")


def test_pressure_refusal_abandons_only_empty_allocation(service, workpiece):
    manager, dynamic = service
    manager._model_content._memory_sampler = lambda: MemorySample(32 * GIB, GIB, GIB, 36 * GIB)
    task = _import(manager, workpiece)
    assert task["status"] == "failed"
    receipt = manager._pose_receipts.query("task008", 1).receipt
    assert receipt["reason_code"] == "model_memory_pressure" and not receipt["committed"]
    assert dynamic.get_block(block_name_for(str(workpiece))) is None
    assert manager._model_content.diagnostics()["retained_items"] == 0
    assert _control(manager, "query")["notices"] == []


@pytest.mark.parametrize("fault", ["queued_after_ack", "menu_installation"])
def test_after_write_failure_preserves_one_publication(service, workpiece, monkeypatch, fault):
    manager, dynamic = service
    deliveries = []

    def receive(message):
        deliveries.append(message)
        if fault == "queued_after_ack" and isinstance(message, ModelDisplayNotice):
            ack = {}
            assert manager.receive_signal("ack", POSE_RECEIPT_ACK, history_session="task008",
                                          operation_number=1, on_result=ack.update)
            assert ack["pose_receipt_status"] == "retired"
            raise RuntimeError("simulated failure after notification entered queue")

    manager.display.set_result_callback(receive)
    if fault == "menu_installation":
        history = manager._model_content.pose_history
        original = history.install_menu
        calls = []

        def install_once(*args):
            calls.append(args)
            if len(calls) == 1:
                raise RuntimeError("simulated failure before menu installation")
            return original(*args)

        monkeypatch.setattr(history, "install_menu", install_once)

    task = _import(manager, workpiece)
    assert task["status"] == "succeeded"
    block = dynamic.get_block(block_name_for(str(workpiece)))
    assert block is not None and block.version == 1
    assert manager._model_content.diagnostics()["retained_items"] == 1
    [notice] = _control(manager, "query")["notices"]
    assert notice["identity"]["version"] == block.version
    target = {key: notice[key] for key in ("identity", "reservation_id")}
    assert _control(manager, "claim", **target)["current"]
    [geometry] = [message for message in deliveries if isinstance(message, ModelUpdated)]
    assert geometry.mesh is block.get("mesh") and geometry.reservation_id == notice["reservation_id"]
    assert _control(manager, "complete", **target, frame_number=1)["settled"]
    assert _control(manager, "complete", **target, frame_number=1)["settled"]
    assert manager._model_content.diagnostics()["pending_display_bytes"] == 0
    assert not _control(manager, "claim", **target)["current"]

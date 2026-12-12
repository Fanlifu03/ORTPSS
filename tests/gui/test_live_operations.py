"""Regression checks for cancellation, resource release, and log filtering."""

from pathlib import Path
from queue import Queue
import sys
from threading import Event
from time import monotonic

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from core.contracts.ui_messages import CommandReply, ResourceSnapshot, TaskEvent
from core.dynamic_memory.history import HistoryManager
from interaction.gui.command_gateway import CommandGateway
from main import build_app_context, build_preview_context
from service.execution.one_shot_compute.stl_import_module import block_name_for


@pytest.fixture
def live():
    context = build_app_context(max_workers=2)
    results = Queue()
    context.display.set_sink(results.put)
    try:
        yield context, results, CommandGateway(context.interactor)
    finally:
        context.throttle.stop()
        context.svc.stop()
        context.log_svc.close()


def _wait_result(results, predicate):
    deadline = monotonic() + 6
    while monotonic() < deadline:
        value = results.get(timeout=max(0, deadline - monotonic()))
        if predicate(value):
            return value
    raise AssertionError("expected result was not published")


def _wait_task(results, task_id, status):
    return _wait_result(
        results, lambda value: isinstance(value, TaskEvent)
        and value.task_id == task_id and value.status == status,
    )


def test_cancelled_reimport_preserves_previous_model(live, tmp_path, monkeypatch):
    import trimesh

    context, results, gateway = live
    path = tmp_path / "reimport.stl"
    trimesh.creation.box().export(path)
    scheduler = context.biz.service_scheduler
    assert scheduler.send_signal("original", "stl_import", path=str(path))
    _wait_task(results, "original", "succeeded")
    block = context.mm.dynamic_memory.get_block(block_name_for(str(path)))
    original = block.get("mesh")
    entered = Event()
    resume = Event()
    load = trimesh.load

    def delayed_load(*args, **kwargs):
        entered.set()
        assert resume.wait(8)
        return load(*args, **kwargs)

    monkeypatch.setattr(trimesh, "load", delayed_load)
    assert scheduler.send_signal("reload", "stl_import", path=str(path))
    try:
        assert entered.wait(6)
        release = gateway.create("resource.release", payload={"block": block.name})
        gateway.send(release)
        rejected = _wait_result(
            results, lambda result: isinstance(result, CommandReply) and result.request_id == release.request_id,
        )
        assert rejected.status == "rejected"

        cancel = gateway.create("task.cancel", payload={"task_id": "reload"})
        assert gateway.send(cancel)
        _wait_task(results, "reload", "cancelling")
        assert context.svc.task_status("reload")["status"] == "cancelling"
    finally:
        resume.set()
    _wait_task(results, "reload", "cancelled")
    assert context.mm.dynamic_memory.get_block(block.name) is block
    assert block.get("mesh") is original
    assert not scheduler.send_cancel("reload")


def test_release_returns_confirmed_result_and_empty_snapshot(live):
    context, results, gateway = live
    assert context.biz.service_scheduler.send_signal("block-request", "allocate", block_name="test-block")
    block = context.mm.dynamic_memory.get_block("test-block")
    block.set("payload", {"value": 42})
    command = gateway.create("resource.release", payload={"block": "test-block"})
    assert gateway.send(command)
    reply = _wait_result(results, lambda result: isinstance(result, CommandReply))
    assert reply.request_id == command.request_id and reply.status == "succeeded"
    assert block.closed and context.mm.dynamic_memory.get_block("test-block") is None
    assert context.biz.service_scheduler.send_signal("snapshot", "resource_monitor")
    snapshot = _wait_result(results, lambda result: isinstance(result, ResourceSnapshot))
    assert snapshot.rows == [] and snapshot.revision == reply.payload["revision"]


def test_queued_import_cancel_releases_its_unused_block(live, tmp_path):
    context, results, gateway = live
    unblock = Event()
    workers = [
        context.svc.thread_processor.submit(unblock.wait, 10)
        for _ in range(context.svc.thread_processor.max_workers)
    ]
    try:
        assert context.biz.service_scheduler.send_signal(
            "queued", "stl_import", path=str(tmp_path / "queued.stl"),
        )
        _wait_task(results, "queued", "queued")
        queued_block = block_name_for(str(tmp_path / "queued.stl"))
        assert context.mm.dynamic_memory.get_block(queued_block) is not None
        assert gateway.send(gateway.create("task.cancel", payload={"task_id": "queued"}))
        _wait_task(results, "queued", "cancelled")
        assert context.mm.dynamic_memory.get_block(queued_block) is None
    finally:
        unblock.set()
        for worker in workers:
            worker.result(timeout=6)


def test_preview_operations_remain_disconnected():
    context = build_preview_context()
    results = []
    context.display.set_sink(results.append)
    gateway = CommandGateway(context.interactor)
    try:
        for action, payload in [
            ("task.cancel", {"task_id": "task.sample.failed"}),
            ("resource.release", {"block": "sample"}),
            ("model.pose.undo", {"block": "sample"}),
            ("model.pose.redo", {"block": "sample"}),
        ]:
            assert not gateway.send(gateway.create(action, mode="preview", payload=payload))
            assert (results[-1].status, results[-1].source) == ("not_connected", "sample")
    finally:
        context.log_svc.close()


def test_log_filter_is_bounded_and_detach_blocks_queued_lines(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from interaction.gui.log_panel import LogPanel
    from logging_service import LoggingService

    app = QApplication.instance() or QApplication([])
    service = LoggingService(console=False)
    panel = LogPanel(service, max_blocks=2)
    panel._filter.setText("keep")
    for message in ("keep-old", "skip", "keep-new"):
        service.info(message)
        app.processEvents()
    assert "keep-new" in panel._view.toPlainText()
    assert "keep-old" not in panel._view.toPlainText()
    assert "skip" not in panel._view.toPlainText()
    service.info("keep-late")
    panel.detach()
    app.processEvents()
    assert "keep-late" not in panel._view.toPlainText()
    panel.close()
    service.close()


def test_pose_undo_redo_preserves_pca_and_other_model(live, tmp_path):
    import numpy as np
    import trimesh

    context, results, gateway = live
    scheduler = context.biz.service_scheduler
    for name in ("first", "second"):
        path = tmp_path / f"{name}.stl"
        trimesh.creation.box(extents=[2, 3, 4]).export(path)
        assert scheduler.send_signal(name, "stl_import", path=str(path))
        _wait_task(results, name, "succeeded")

    block = context.mm.dynamic_memory.get_block(block_name_for(str(tmp_path / "first.stl")))
    other = context.mm.dynamic_memory.get_block(block_name_for(str(tmp_path / "second.stl")))
    original = block.get("mesh").vertices.copy()
    other_mesh = other.get("mesh")
    original_pca = block.get("pca")
    matrix = np.array([[0, -2, 0, 4], [1.2, 0, 0, 3], [0, 0, 1.5, 2], [0, 0, 0, 1]])

    assert scheduler.send_signal(
        "first-pose", "model_transform", block_name=block.name, matrix=matrix.ravel().tolist(),
    )
    event = _wait_task(results, "first-pose", "succeeded")
    assert event.diagnostics["can_undo"] and not event.diagnostics["can_redo"]
    edited = block.get("mesh").vertices.copy()
    edited_pca = block.get("pca")

    def restore(action, expected="succeeded"):
        command = gateway.create(action, payload={"block": block.name})
        assert gateway.send(command)
        return _wait_task(results, command.request_id, expected)

    for _ in range(4):
        event = restore("model.pose.undo")
        assert not event.diagnostics["can_undo"] and event.diagnostics["can_redo"]
        np.testing.assert_allclose(block.get("mesh").vertices, original, atol=1e-11, rtol=0)
        assert block.get("pca") == original_pca
        event = restore("model.pose.redo")
        assert event.diagnostics["can_undo"] and not event.diagnostics["can_redo"]
        np.testing.assert_allclose(block.get("mesh").vertices, edited, atol=1e-11, rtol=0)
        assert block.get("pca") == edited_pca
    assert other.get("mesh") is other_mesh

    restore("model.pose.undo")
    assert scheduler.send_signal(
        "new-edit", "model_transform", block_name=block.name, matrix=matrix.ravel().tolist(),
    )
    assert not _wait_task(results, "new-edit", "succeeded").diagnostics["can_redo"]
    assert scheduler.send_signal("reload-first", "stl_import", path=str(tmp_path / "first.stl"))
    assert not _wait_task(results, "reload-first", "succeeded").diagnostics["can_undo"]
    event = restore("model.pose.undo", "failed")
    assert not event.diagnostics["can_undo"]
    np.testing.assert_array_equal(block.get("mesh").vertices, original)


def test_pose_restore_rejects_external_block_version_change(live, tmp_path):
    import numpy as np
    import trimesh

    context, results, gateway = live
    path = tmp_path / "pose.stl"
    trimesh.creation.box().export(path)
    scheduler = context.biz.service_scheduler
    assert scheduler.send_signal("pose-import", "stl_import", path=str(path))
    _wait_task(results, "pose-import", "succeeded")
    block = context.mm.dynamic_memory.get_block(block_name_for(str(path)))
    matrix = np.eye(4)
    matrix[0, 3] = 2
    task_id = "pose-initial-edit"
    assert scheduler.send_signal(task_id, "model_transform", block_name=block.name, matrix=matrix.ravel().tolist())
    _wait_task(results, task_id, "succeeded")
    current = block.get("mesh")
    block.set("external", "new version")
    command = gateway.create("model.pose.undo", payload={"block": block.name})
    assert gateway.send(command)
    event = _wait_task(results, command.request_id, "failed")
    assert not event.diagnostics["can_undo"] and block.get("mesh") is current


def test_cancelling_pose_restore_keeps_geometry_and_history(live, tmp_path, monkeypatch):
    import numpy as np
    import trimesh

    context, results, gateway = live
    path = tmp_path / "cancel-pose.stl"
    trimesh.creation.box().export(path)
    scheduler = context.biz.service_scheduler
    assert scheduler.send_signal("cancel-pose-import", "stl_import", path=str(path))
    _wait_task(results, "cancel-pose-import", "succeeded")
    block = context.mm.dynamic_memory.get_block(block_name_for(str(path)))
    matrix = np.eye(4)
    matrix[0, 3] = 4
    assert scheduler.send_signal("edit-to-cancel", "model_transform", block_name=block.name, matrix=matrix.ravel().tolist())
    _wait_task(results, "edit-to-cancel", "succeeded")
    edited = block.get("mesh")
    begin_commit = context.svc._begin_commit
    at_commit = Event()
    resume = Event()

    def wait_before_commit(task_id):
        at_commit.set()
        assert resume.wait(8)
        begin_commit(task_id)

    monkeypatch.setattr(context.svc, "_begin_commit", wait_before_commit)
    undo = gateway.create("model.pose.undo", payload={"block": block.name})
    assert gateway.send(undo)
    try:
        assert at_commit.wait(6)
        assert not scheduler.send_signal(
            "concurrent-redo", "model.pose.redo", block_name=block.name,
        )
        # Rejection before admission must not create a second failed task.
        assert context.svc.task_status("concurrent-redo") is None
        assert gateway.send(gateway.create("task.cancel", payload={"task_id": undo.request_id}))
    finally:
        resume.set()
    event = _wait_task(results, undo.request_id, "cancelled")
    assert event.diagnostics["can_undo"] and not event.diagnostics["can_redo"]
    assert block.get("mesh") is edited


def test_history_limit_bounds_undo_depth():
    history = HistoryManager(max_history=32)
    for value in range(40):
        history.record_change("block", "mesh.pose", value, value + 1)
    for expected in range(39, 7, -1):
        assert history.peek_undo().old_value == expected
        assert history.undo().old_value == expected
    assert not history.can_undo()
    assert history.peek_redo().old_value == 8

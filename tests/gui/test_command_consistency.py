"""Regression checks for the workbench command and model identity boundaries."""
from pathlib import Path
import sys
from unittest.mock import Mock, call

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from business.business_scheduler import BusinessScheduler
from business.modules.ui_operations import workbench_operations
from business.modules.ui_shell import register_ui_handlers
from core.contracts.model_messages import ModelUpdated, PcaUpdated
from core.contracts.ui_messages import CommandReply
from interaction.gui.command_gateway import CommandGateway
from interaction.input.input_interactor import InputInteractor
from interaction.output.display import Display
from interaction.output.output_interactor import OutputInteractor


def test_legacy_capability_and_command_reply_share_local_only_reason():
    replies = []
    biz = BusinessScheduler()
    biz.set_output_interactor(OutputInteractor(Display(replies.append)))
    register_ui_handlers(biz, [], ["view.resource_monitor"], mode="normal")
    gateway = CommandGateway(InputInteractor(sink=biz.receive_input))
    gateway.send(gateway.create("workbench.capabilities"))
    capability = replies.pop().payload["capabilities"][0]
    assert capability["available"] is False
    assert capability["reason_code"] == "local_only"
    assert gateway.send(gateway.create("view.resource_monitor")) is False
    reply = replies.pop()
    assert isinstance(reply, CommandReply)
    assert (reply.status, reply.reason_code) == ("rejected", "local_only")


def test_model_operations_forward_one_task_with_original_context():
    svc = Mock()
    svc.send_signal.return_value = True
    replies = []
    biz = Mock(service_scheduler=svc, on_result=replies.append)
    handlers = workbench_operations(biz)
    request = {"request_id": "r1", "action_id": "model.transform", "project_id": "p",
               "ui_generation": 4, "input_version": 12,
               "payload": {"block": "block-a", "matrix": [1] * 16}}
    assert handlers["model.transform"]({"task_id": "r1", "kind": "model.transform", "request": request})
    svc.send_signal.assert_called_once()
    args, kwargs = svc.send_signal.call_args
    assert args[:2] == ("r1", "model_transform")
    assert kwargs["request_context"] == {
        "request_id": "r1", "project_id": "p", "ui_generation": 4, "input_version": 12,
    }
    assert len(replies) == 1 and replies[0].status == "accepted"


def test_import_path_is_one_stl_task_at_the_business_boundary():
    svc = Mock()
    svc.send_signal.return_value = True
    replies = []
    handlers = workbench_operations(Mock(service_scheduler=svc, on_result=replies.append))
    request = {"request_id": "r-import", "action_id": "import.workpiece", "project_id": None,
               "ui_generation": 0, "input_version": None,
               "payload": {"path": "C:/part.stl"}}
    assert handlers["import.workpiece"]({"task_id": "r-import", "kind": "import.workpiece", "request": request})
    svc.send_signal.assert_called_once_with(
        "r-import", "stl_import", path="C:/part.stl",
        request_context={"request_id": "r-import", "project_id": None,
                         "ui_generation": 0, "input_version": None},
    )
    assert len(replies) == 1 and replies[0].status == "accepted"


def test_gui_import_multiselect_submits_one_command_per_path():
    from interaction.gui.main_window import MainWindow

    controller = Mock()
    view = type("WindowStub", (), {})()
    view._file_dialog = Mock()
    view._file_dialog.get_open_paths.return_value = ["one.stl", "two.stl"]
    view._controller = controller
    task_dock = Mock()
    view._workbench_docks = {"view.tasks": task_dock}
    MainWindow._on_import_stl(view)
    task_dock.show.assert_called_once_with()
    task_dock.raise_.assert_called_once_with()
    assert controller.submit.call_args_list == [
        call("import.workpiece", {"path": "one.stl"}),
        call("import.workpiece", {"path": "two.stl"}),
    ]


def test_main_window_dispatches_only_typed_results_and_ignores_unknown_geometry_dict():
    from interaction.gui.main_window import MainWindow

    view = type("WindowStub", (), {})()
    view._closing = False
    view._controller = Mock()
    view._controller.handle_result.return_value = False
    view._mode = "normal"
    view._current_block = "block-a"
    view._pca_request = 7
    view._model_versions = {"block-a": 2}
    view._viewport = Mock()
    view._pca_ball_enabled = True
    view._pose_dialog = None
    view._draw_pca_ball = Mock()
    view.statusBar = Mock(return_value=Mock())
    view._display_model = Mock()
    MainWindow._on_display_gui(view, ModelUpdated("block-a", "x.stl", 3, object()))
    view._display_model.assert_called_once()
    view._model_versions["block-a"] = 3
    MainWindow._on_display_gui(view, PcaUpdated("block-a", 7, {"center": [0, 0, 0]}, 3))
    view._draw_pca_ball.assert_called_once_with({"center": [0, 0, 0]})
    MainWindow._on_display_gui(view, PcaUpdated("block-a", 7, {"center": [1, 1, 1]}, 2))
    view._draw_pca_ball.assert_called_once()
    MainWindow._on_display_gui(view, {"axes": [1, 2, 3], "center": [1, 2, 3]})
    view._draw_pca_ball.assert_called_once_with({"center": [0, 0, 0]})


def test_typed_model_results_have_fixed_identity_fields():
    mesh = object()
    model = ModelUpdated("block-a", "same.stl", 3, mesh, True)
    pca = PcaUpdated("block-a", 8, {"center": [0, 0, 0]}, 3)
    assert (model.block, model.source, model.version, model.mesh, model.restoring_pose) == (
        "block-a", "same.stl", 3, mesh, True,
    )
    assert (pca.block, pca.request, pca.version) == ("block-a", 8, 3)


def test_same_basename_source_is_ambiguous_but_block_identity_is_exact():
    from threading import RLock
    from interaction.gui.viewport_widget import ViewportWidget

    viewport = ViewportWidget.__new__(ViewportWidget)
    viewport._lock = RLock()
    viewport._models = {
        "block-a": {"source": "part.stl", "block": "block-a"},
        "block-b": {"source": "part.stl", "block": "block-b"},
    }
    assert viewport._resolve_model_identity("part.stl") is None
    assert viewport.model_block("part.stl") is None
    assert viewport.model_block("block-a") == "block-a"
    assert viewport._resolve_model_identity("block-b") == "block-b"


@pytest.mark.parametrize("action_id", ["import.workpiece", "model.transform"])
def test_accepted_model_command_can_be_finalized_without_pending_leak(monkeypatch, action_id):
    from PySide6.QtWidgets import QApplication, QLabel, QMainWindow
    from interaction.gui.panels.workbench_panels import WorkbenchPanels
    from interaction.gui.workbench_controller import WorkbenchController

    app = QApplication.instance() or QApplication([])
    window = QMainWindow()
    panels = WorkbenchPanels(window)
    sent = []
    interactor = Mock()
    interactor.emit_low_frequency.side_effect = lambda signal: sent.append(signal) or True
    controller = WorkbenchController(
        window, interactor, Mock(plotter=None), mode="normal", tree=panels.project_tree,
        properties=panels.properties, layers=panels.layers, path_points=panels.path_points,
        tasks=panels.tasks, selection_label=QLabel(window), on_live_select=Mock(),
    )
    request_id = controller.submit(action_id, {"path": "a.stl"} if action_id == "import.workpiece" else {})
    command = controller._pending[request_id]
    assert controller.handle_result(CommandReply(
        "command_reply", request_id, action_id, command.project_id, command.ui_generation,
        "accepted", "live", message="accepted",
    ))
    assert request_id not in controller._pending
    window.close()
    app.processEvents()


def test_failed_or_cancelled_transform_resets_drag_preview():
    from core.contracts.ui_messages import TaskEvent
    from interaction.gui.main_window import MainWindow

    view = type("WindowStub", (), {})()
    view._closing = False
    view._controller = Mock()
    view._controller.handle_result.return_value = True
    view._viewport = Mock()
    view._current_block = "block-a"
    view._pca_cache = {"center": [0, 0, 0], "axes": [[1, 0, 0]], "values": [1]}
    view._pose_dialog = Mock()
    event = TaskEvent("r", "t", "p", 0, None, 1, "failed",
                      diagnostics={"action_id": "model.transform", "block": "block-a"})
    MainWindow._on_display_gui(view, event)
    view._viewport.restore_committed_transform.assert_called_once_with("block-a")
    view._pose_dialog.update_pca.assert_called_once_with(view._pca_cache)


def test_restore_committed_transform_resets_model_and_pca_handles():
    from interaction.gui.viewport_widget import ViewportWidget

    class Actor:
        def __init__(self):
            self.matrix = None

        def SetUserMatrix(self, matrix):
            self.matrix = matrix

    actor, handle = Actor(), Actor()
    view = type("ViewportStub", (), {})()
    view._lock = __import__("threading").RLock()
    view._models = {"block-a": {"actor": actor}}
    view._pca_ball_actors = [handle]
    view._selected_block = "block-a"
    view._interactor = None
    assert ViewportWidget.restore_committed_transform(view, "block-a")
    assert actor.matrix is handle.matrix
    assert actor.matrix.GetElement(0, 0) == 1
    assert actor.matrix.GetElement(0, 3) == 0


def test_restore_other_model_does_not_reset_current_gizmo_handles():
    from interaction.gui.viewport_widget import ViewportWidget

    class Actor:
        def __init__(self): self.matrix = None
        def SetUserMatrix(self, matrix): self.matrix = matrix

    actor, handle = Actor(), Actor()
    view = type("ViewportStub", (), {})()
    view._lock = __import__("threading").RLock()
    view._models = {"block-a": {"actor": actor}}
    view._pca_ball_actors = [handle]
    view._selected_block = "block-b"
    view._interactor = None
    assert ViewportWidget.restore_committed_transform(view, "block-a")
    assert actor.matrix is not None
    assert handle.matrix is None


def test_resource_snapshot_removal_clears_live_selection(monkeypatch):
    from PySide6.QtWidgets import QApplication, QLabel, QMainWindow
    from core.contracts.ui_messages import ResourceSnapshot
    from interaction.gui.panels.workbench_panels import WorkbenchPanels
    from interaction.gui.workbench_controller import WorkbenchController

    app = QApplication.instance() or QApplication([])
    window = QMainWindow()
    panels = WorkbenchPanels(window)
    resources = Mock()
    resources._rows = {"block-a": {"block": "block-a"}}
    resources.isVisible.return_value = True
    resources.update_snapshot.side_effect = lambda rows: setattr(
        resources, "_rows", {row["block"]: row for row in rows},
    )
    on_select, on_release = Mock(), Mock()
    controller = WorkbenchController(
        window, None, Mock(plotter=None), mode="normal", tree=panels.project_tree,
        properties=panels.properties, layers=panels.layers, path_points=panels.path_points,
        tasks=panels.tasks, selection_label=QLabel(window), on_live_select=on_select,
        resources=resources, on_release=on_release,
    )
    controller.state.entities["live:block-a"] = {
        "entity_id": "live:block-a", "kind": "mesh", "name": "a.stl", "block": "block-a",
    }
    controller.state.selected_id = "live:block-a"
    controller.handle_result(ResourceSnapshot(2, []))
    on_select.assert_called_once_with(None, None)
    on_release.assert_called_once_with("block-a")
    assert "live:block-a" not in controller.state.entities
    window.close()
    app.processEvents()


def test_busy_release_returns_single_rejection_and_no_failed_task_event():
    from queue import Queue
    from core.contracts.ui_messages import TaskEvent
    from main import build_app_context

    context = build_app_context(max_workers=1)
    results = Queue()
    context.display.set_sink(results.put)
    try:
        context.svc._tasks["busy-task"] = {
            "kind": "write", "params": {}, "status": "running", "block_name": "block-a",
        }
        gateway = CommandGateway(context.interactor)
        command = gateway.create("resource.release", payload={"block": "block-a"})
        assert gateway.send(command)
        reply = results.get(timeout=2)
        assert isinstance(reply, CommandReply)
        assert reply.request_id == command.request_id and reply.status == "rejected"
        assert results.empty()
    finally:
        context.svc._tasks.pop("busy-task", None)
        context.throttle.stop()
        context.svc.stop()
        context.log_svc.close()

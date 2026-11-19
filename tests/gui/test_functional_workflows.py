"""End-to-end checks for important workbench user workflows."""

from queue import Empty, Queue
from time import monotonic
from unittest.mock import Mock, call

import pytest


def test_import_menu_action_submits_every_selected_stl(monkeypatch, fixed_id_stl_paths):
    """Triggering the actual legacy menu action routes each chosen file to the controller."""
    from PySide6.QtGui import QAction
    from PySide6.QtWidgets import QApplication

    from interaction.gui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    action = QAction("Import STL")
    dialog = Mock()
    paths = [str(path) for path in fixed_id_stl_paths]
    dialog.get_open_paths.return_value = paths
    controller = Mock()
    view = type("WindowStub", (), {})()
    view._act_import_stl = action
    view._file_dialog = dialog
    view._controller = controller
    task_dock = Mock()
    view._workbench_docks = {"view.tasks": task_dock}
    view._on_import_stl = MainWindow._on_import_stl.__get__(view)

    MainWindow._connect_actions(view)
    action.trigger()
    app.processEvents()

    dialog.get_open_paths.assert_called_once_with(kind="stl", title="导入 STL 模型（可多选）")
    assert controller.submit.call_args_list == [call("import.workpiece", {"path": path}) for path in paths]
    task_dock.show.assert_called_once_with()
    task_dock.raise_.assert_called_once_with()


def test_import_menu_action_with_empty_selection_submits_nothing(monkeypatch):
    """Canceling the file picker leaves the workbench command stream untouched."""
    from PySide6.QtGui import QAction
    from PySide6.QtWidgets import QApplication

    from interaction.gui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    action = QAction("Import STL")
    view = type("WindowStub", (), {})()
    view._act_import_stl = action
    view._file_dialog = Mock()
    view._file_dialog.get_open_paths.return_value = []
    view._controller = Mock()
    view._on_import_stl = MainWindow._on_import_stl.__get__(view)

    MainWindow._connect_actions(view)
    action.trigger()
    app.processEvents()

    view._controller.submit.assert_not_called()


@pytest.mark.parametrize("model_id", ["ORTPSS-001", "ORTPSS-002"])
def test_fixed_id_stl_import_completes_through_gateway_and_service(fixed_id_stl, model_id):
    """A configured STL sample reaches the real command and compute pipeline."""
    from core.contracts.ui_messages import CommandReply, TaskEvent
    from interaction.gui.command_gateway import CommandGateway
    from main import build_app_context
    from service.execution.one_shot_compute.stl_import_module import block_name_for

    path = fixed_id_stl(model_id)
    context = build_app_context(max_workers=2)
    results = Queue()
    context.display.set_sink(results.put)
    gateway = CommandGateway(context.interactor)
    try:
        command = gateway.create("import.workpiece", payload={"path": str(path)})
        assert gateway.send(command)
        deadline = monotonic() + 12
        reply = task = None
        while monotonic() < deadline and (reply is None or task is None):
            try:
                value = results.get(timeout=max(0, deadline - monotonic()))
            except Empty:
                pytest.fail(f"Timed out waiting for {model_id} import from {path}")
            if isinstance(value, CommandReply) and value.request_id == command.request_id:
                reply = value
            if isinstance(value, TaskEvent) and value.task_id == command.request_id:
                if value.status == "succeeded":
                    task = value
                elif value.status in {"failed", "cancelled"}:
                    raise AssertionError(f"fixed-ID import ended as {value.status}: {value.diagnostics}")
        assert reply is not None and reply.status == "accepted"
        assert task is not None
        block = context.mm.dynamic_memory.get_block(block_name_for(str(path)))
        assert block is not None
        mesh = block.get("mesh")
        assert len(mesh.faces) > 0
        assert mesh.metadata["source"] == path.name
        assert block.get("pca") is not None
    finally:
        context.display.set_sink(None)
        context.throttle.stop()
        context.svc.stop()
        context.log_svc.close()

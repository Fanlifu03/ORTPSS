"""TASK-007 P3: projection results and cancelled async work follow history rules."""

from time import monotonic, sleep

import pytest


def wait_for(app, predicate, timeout=10, message="Expected workbench state did not arrive"):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        app.processEvents()
        if predicate():
            return
        sleep(0.01)
    pytest.fail(message)


def _live_task_for_request(controller, request_id):
    return next((task for task in controller._live_tasks.values()
                 if task.request_id == request_id), None)


def _workbench(monkeypatch, tmp_path):
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication
    from interaction.gui import main_window
    from interaction.gui.defect_projection_dialog import SAMPLE_SCENE
    from interaction.gui.preview_window_session import create_workbench_window
    from main import build_app_context

    settings = QSettings(str(tmp_path / "workbench.ini"), QSettings.Format.IniFormat)
    monkeypatch.setattr(main_window, "QSettings", lambda *_: settings)
    app = QApplication.instance() or QApplication([])
    context = build_app_context(max_workers=2)
    window = create_workbench_window(context, mode="normal")
    asset = SAMPLE_SCENE.with_name("plane.stl")
    controller = window._controller
    import_task = controller.submit("import.workpiece", {"path": str(asset)})
    wait_for(app, lambda: controller._projection_target() is not None
             and (task := _live_task_for_request(controller, import_task)) is not None
             and task.status == "succeeded",
             message="Correlated workpiece import did not publish its target and succeed")
    return app, context, window, controller, asset, SAMPLE_SCENE.with_name("scene.json")


def _close(app, context, window):
    window.close()
    app.processEvents()
    context.throttle.stop()
    context.svc.stop()
    context.log_svc.close()


def test_projection_result_undo_restores_overlay_and_redo_restores_inputs_only(monkeypatch, tmp_path):
    from core.contracts.ui_messages import DEFECT_PROJECT_ACTION

    app, context, window, controller, _asset, scene = _workbench(monkeypatch, tmp_path)
    overlays = {}
    monkeypatch.setattr(window._viewport, "add_overlay", lambda name, mesh, **_: overlays.setdefault(name, mesh))
    monkeypatch.setattr(window._viewport, "remove_overlay", lambda name: overlays.pop(name, None))
    try:
        window._action_registry.actions[DEFECT_PROJECT_ACTION].trigger()
        dialog = controller._projection_dialog
        assert dialog.load_scene(scene)
        dialog.project.click()
        wait_for(app, lambda: controller._projection_result is not None and dialog.project.isEnabled())
        result = controller._projection_result
        original_coordinates = tuple(dialog.table.item(0, col).text() for col in (7, 8, 9))
        assert overlays and controller._layers.defects.topLevelItemCount() == 2

        old_pixel = dialog.table.item(0, 5).text()
        edited_pixel = "321" if old_pixel != "321" else "322"
        dialog.table.item(0, 5).setText(edited_pixel)
        assert controller._projection_result is None
        assert not overlays
        assert dialog.table.item(0, 7).text() == ""
        window._action_registry.actions["history.undo"].trigger()
        assert controller._projection_result == result
        assert overlays
        assert tuple(dialog.table.item(0, col).text() for col in (7, 8, 9)) == original_coordinates
        assert controller._layers.defects.topLevelItemCount() == 2

        window._action_registry.actions["history.redo"].trigger()
        assert controller._projection_result is None
        assert not overlays
        assert dialog.table.item(0, 5).text() == edited_pixel
        assert dialog.table.item(0, 7).text() == ""
        assert dialog.project.isEnabled()
    finally:
        _close(app, context, window)


def test_move_undo_keeps_old_draft_until_matching_scene_is_loaded(monkeypatch, tmp_path):
    import json
    from core.contracts.ui_messages import DEFECT_PROJECT_ACTION

    app, context, window, controller, _asset, scene = _workbench(monkeypatch, tmp_path)
    overlays = {}
    monkeypatch.setattr(window._viewport, "add_overlay", lambda name, mesh, **_: overlays.setdefault(name, mesh))
    monkeypatch.setattr(window._viewport, "remove_overlay", lambda name: overlays.pop(name, None))
    try:
        window._action_registry.actions[DEFECT_PROJECT_ACTION].trigger()
        dialog = controller._projection_dialog
        assert dialog.load_scene(scene)
        seed_pixel = dialog.table.item(0, 5).text()
        old_pixel = "321" if seed_pixel != "321" else "322"
        dialog.table.item(0, 5).setText(old_pixel)
        dialog.project.click()
        wait_for(app, lambda: controller._projection_result is not None and dialog.project.isEnabled())
        target = controller._projection_target()
        draft = dialog.capture_draft()
        pixels = tuple(dialog.table.item(0, col).text() for col in (5, 6))
        transform = [1, 0, 0, 12, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]
        move_task = controller.submit("model.transform", {"block": target[0], "matrix": transform})
        undo_action = window._action_registry.actions["history.undo"]
        history = controller._undo_session.history
        wait_for(app, lambda: (current := controller._projection_target()) is not None
                 and current[2] > target[2]
                 and (task := _live_task_for_request(controller, move_task)) is not None
                 and task.status == "succeeded"
                 and undo_action.isEnabled()
                 and history.undo_label == f"移动 {target[1]}",
                 message="Transform did not publish, succeed, and enable Undo for its history step")
        moved_revision = controller._projection_target()[2]
        assert not overlays and controller._projection_result is None
        assert not dialog.project.isEnabled()

        undo_action.trigger()
        wait_for(app, lambda: (current := controller._projection_target()) is not None
                 and current[2] > moved_revision and history._move is None,
                 message="Undo did not publish the restored workpiece revision")
        assert controller._projection_result is None  # restored draft is not auto-applied
        assert dialog.capture_draft().source_path == draft.source_path
        assert dialog.capture_draft().input_signature == draft.input_signature
        assert tuple(dialog.table.item(0, col).text() for col in (5, 6)) == pixels
        assert all(dialog.table.item(0, col).text() == "" for col in (7, 8, 9))
        assert not dialog.project.isEnabled()
        assert not overlays

        # The retained draft remains bound to its old revision. A newly authored
        # manifest for the now-current revision can be loaded without applying it.
        moved_manifest = json.loads(scene.read_text(encoding="utf-8"))
        moved_manifest["mesh"]["uri"] = str(_asset.resolve())
        moved_manifest["mesh"]["mesh_revision"] = controller._projection_target()[2]
        moved_manifest["image"]["uri"] = str(scene.with_name("scene.png").resolve())
        matching_scene = tmp_path / "matching-current-revision.json"
        matching_scene.write_text(json.dumps(moved_manifest), encoding="utf-8")
        assert dialog.load_scene(matching_scene)
        assert controller._projection_result is None
        assert dialog.project.isEnabled()
        assert dialog.capture_draft().source_path == str(matching_scene.resolve())
        assert dialog.capture_draft().scene["mesh"]["mesh_revision"] == controller._projection_target()[2]
        assert dialog.table.item(0, 5).text() != old_pixel  # old edit was not applied on load
        assert dialog._apply_previous_button.isEnabled()
        dialog._apply_previous_button.click()
        recovered = dialog.capture_draft()
        assert recovered.source_path == str(matching_scene.resolve())
        assert recovered.scene["mesh"]["mesh_revision"] == controller._projection_target()[2]
        assert dialog.table.item(0, 5).text() == old_pixel
        assert recovered.input_signature != draft.input_signature
        assert dialog.project.isEnabled()
        assert controller._projection_result is None
    finally:
        _close(app, context, window)


def test_cancelled_projection_can_be_rerun_from_selected_terminal_task(monkeypatch, tmp_path):
    from PySide6.QtWidgets import QToolButton

    from core.contracts.model_messages import SurfaceProjectionUpdated
    from core.contracts.ui_messages import DEFECT_PROJECT_ACTION
    from service.execution.one_shot_compute import surface_projection
    from threading import Event

    app, context, window, controller, _asset, scene = _workbench(monkeypatch, tmp_path)
    entered, release = Event(), Event()
    rerun_entered, rerun_release = Event(), Event()
    calls, old_outputs = [], []
    real_project_scene = surface_projection.project_scene

    def delayed_first(*args, **kwargs):
        calls.append(args[2])
        if len(calls) == 1:
            old_outputs.append(real_project_scene(*args, **{**kwargs, "check_cancelled": None}))
            entered.set()
            assert release.wait(10)
        elif len(calls) == 2:
            rerun_entered.set()
            assert rerun_release.wait(10)
        return real_project_scene(*args, **kwargs)

    monkeypatch.setattr(surface_projection, "project_scene", delayed_first)
    try:
        window._action_registry.actions[DEFECT_PROJECT_ACTION].trigger()
        dialog = controller._projection_dialog
        assert dialog.load_scene(scene)
        dialog.project.click()
        wait_for(app, entered.is_set)
        old_request = controller._projection_session._run.request_id
        wait_for(app, lambda: (task := _live_task_for_request(controller, old_request)) is not None
                 and task.diagnostics.get("action_id") == DEFECT_PROJECT_ACTION,
                 message="Correlated projection task was not published")
        projection_task = _live_task_for_request(controller, old_request)
        panel = controller._tasks
        row = next(row for row in range(panel.table.rowCount())
                   if panel.table.item(row, 0).text() == projection_task.task_id
                   and panel.table.item(row, 1).text() == DEFECT_PROJECT_ACTION)
        panel.table.selectRow(row)
        rerun = window._action_registry.actions["task.rerun"]
        cancel = window._action_registry.actions["task.cancel"]
        assert not rerun.isEnabled()
        wait_for(app, cancel.isEnabled, message="Selected projection task did not enable Cancel")
        clear_finished = panel.findChild(QToolButton, "clearFinishedTasksButton")
        assert clear_finished.isEnabled()
        clear_finished.click()
        assert panel.selected_task()["task_id"] == projection_task.task_id
        assert panel.table.rowCount() == 1 and cancel.isEnabled()
        cancel.trigger()
        wait_for(app, lambda: panel.selected_task()["status"] == "cancelling")
        assert not rerun.isEnabled()
        release.set()
        wait_for(app, lambda: controller._tasks.selected_task() is not None
                 and controller._tasks.selected_task()["status"] == "cancelled")
        old_task = controller._tasks.selected_task()["task_id"]
        wait_for(app, rerun.isEnabled, message="Cancelled projection task did not enable Rerun")
        original_pixel = dialog.table.item(0, 5).text()
        dialog.table.item(0, 5).setText("999" if original_pixel != "999" else "998")
        rerun.trigger()
        assert len(calls) == 1
        assert "输入已变化" in window.statusBar().currentMessage()
        dialog.table.item(0, 5).setText(original_pixel)
        assert rerun.isEnabled()
        rerun.trigger()
        wait_for(app, rerun_entered.is_set)
        block, _source, revision, frame, _path = controller._projection_target()
        controller.handle_result(SurfaceProjectionUpdated(
            old_request, old_task, controller.state.project_id, controller.state.generation,
            block, revision, frame, old_outputs[0],
        ))
        assert controller._projection_result is None and not dialog.project.isEnabled()
        rerun_release.set()
        wait_for(app, lambda: controller._projection_result is not None and dialog.project.isEnabled())
        assert len(calls) == 2 and calls[0] == calls[1]
        assert controller._projection_result.request_id != old_request
        assert any(task.get("task_id") == old_task and task["status"] == "cancelled"
                   for task in controller._tasks._tasks)

    finally:
        release.set()
        rerun_release.set()
        _close(app, context, window)


def test_projection_dialog_routes_history_after_camera_edit_ends(monkeypatch, tmp_path):
    from core.contracts.ui_messages import DEFECT_PROJECT_ACTION
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    app, context, window, controller, _asset, scene = _workbench(monkeypatch, tmp_path)
    try:
        window.show()
        window._action_registry.actions[DEFECT_PROJECT_ACTION].trigger()
        dialog = controller._projection_dialog
        assert dialog.load_scene(scene)
        dialog.project.click()
        wait_for(app, lambda: controller._projection_result is not None and dialog.project.isEnabled())
        result = controller._projection_result
        history = controller._undo_session.history
        count = history.cursor
        original_intrinsics = dialog.intrinsics.text()

        dialog.intrinsics.setFocus()
        wait_for(app, dialog.intrinsics.hasFocus)
        QTest.keyClick(dialog.intrinsics, Qt.Key_A, Qt.ControlModifier)
        QTest.keyClicks(dialog.intrinsics, "bad")
        assert controller._projection_result is None and history.cursor == count and history.pending
        QTest.keyClick(dialog.intrinsics, Qt.Key_Escape)
        assert dialog.intrinsics.text() == original_intrinsics
        assert controller._projection_result == result and history.cursor == count and not history.pending

        dialog.project.setFocus()
        QTest.keyClick(dialog.project, Qt.Key_Z, Qt.ControlModifier)
        assert controller._projection_result is None and dialog.project.isEnabled()
        assert "输入已恢复" in dialog.status.text()
        QTest.keyClick(dialog.project, Qt.Key_Z, Qt.ControlModifier)
        assert not dialog.has_scene and not dialog.project.isEnabled()
        QTest.keyClick(dialog, Qt.Key_Y, Qt.ControlModifier)
        assert dialog.has_scene and dialog.project.isEnabled() and controller._projection_result is None
        QTest.keyClick(dialog.project, Qt.Key_Y, Qt.ControlModifier)
        assert controller._projection_result == result and history.cursor == count
    finally:
        _close(app, context, window)

"""End-to-end regression for workbench global history routing."""
from concurrent.futures import Future
from pathlib import Path
from shutil import copy2
from time import monotonic, sleep

import numpy as np
import trimesh
from PySide6.QtCore import QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from core.contracts.ui_messages import POSE_PLAYBACK_ACTION, POSE_RECEIPT_ACK, CommandReply
from interaction.gui import main_window
from interaction.gui.preview_window_session import create_workbench_window
from main import build_app_context
from service.task_registry import TaskSpec


def _wait(app, predicate, timeout=15):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        sleep(.01)
    return False


def test_global_history_restores_visibility_and_pose_without_changing_selection(monkeypatch, tmp_path):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(main_window, "QSettings", lambda *_: QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat))
    context = build_app_context(max_workers=2)
    window = create_workbench_window(context, mode="normal")
    controller = window._controller
    try:
        source = Path(__file__).parents[1] / "fixtures" / "surface_projection" / "plane.stl"
        for name in ("A", "B"):
            target_dir = tmp_path / name
            target_dir.mkdir()
            target = target_dir / f"{name}.stl"
            if name == "B":
                trimesh.creation.box().export(target)
            else:
                copy2(source, target)
            controller.submit("import.workpiece", {"path": str(target)})
            assert _wait(app, lambda p=target: any(e.get("projection_target") and Path(e["projection_target"][4]) == p.resolve()
                                                   for e in controller.state.entities.values()))
        a, b = [e for e in controller.state.entities.values() if e.get("kind") == "mesh"]
        window.show()
        window.activateWindow()
        QTest.qWait(100)
        controller.select_live_model(b["block"])
        controller.set_model_visible(a["block"], False)
        assert not a["visible"] and controller.state.selected_id == b["entity_id"]
        QTest.keyClick(window, Qt.Key_Z, Qt.ControlModifier)
        assert _wait(app, lambda: controller.state.entities[a["entity_id"]]["visible"])
        assert controller.state.selected_id == b["entity_id"]
        QTest.keyClick(window, Qt.Key_Y, Qt.ControlModifier)
        assert _wait(app, lambda: not controller.state.entities[a["entity_id"]]["visible"])

        QTest.keyClick(window, Qt.Key_Z, Qt.ControlModifier)
        assert _wait(app, lambda: controller.state.entities[a["entity_id"]]["visible"])

        before = np.asarray(context.mm.dynamic_memory.get_block(b["block"]).get("mesh").vertices).copy()
        matrix = [1, 0, 0, 2, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]
        controller.submit("model.transform", {"block": b["block"], "matrix": matrix})
        assert _wait(app, lambda: not np.array_equal(context.mm.dynamic_memory.get_block(b["block"]).get("mesh").vertices, before))
        controller.set_model_visible(a["block"], False)
        QTest.keyClick(window, Qt.Key_Z, Qt.ControlModifier)
        assert _wait(app, lambda: controller.state.entities[a["entity_id"]]["visible"])
        assert _wait(app, lambda: not controller._undo_session._acks)
        dropped = []

        def drop_first_terminal(event):
            if (event.diagnostics.get("action_id") == POSE_PLAYBACK_ACTION
                    and event.status == "succeeded" and not dropped):
                dropped.append(event)
            else:
                context.biz.on_result(event)

        context.svc.set_task_event_callback(drop_first_terminal)
        original_handle_reply = controller.handle_result
        acks = []

        def drop_first_ack(event):
            if isinstance(event, CommandReply) and event.action_id == POSE_RECEIPT_ACK:
                acks.append(event)
                if len(acks) == 1:
                    return True
            return original_handle_reply(event)

        monkeypatch.setattr(controller, "handle_result", drop_first_ack)
        QTest.keyClick(window, Qt.Key_Z, Qt.ControlModifier)
        assert _wait(app, lambda: dropped)
        assert _wait(app, lambda: np.array_equal(context.mm.dynamic_memory.get_block(b["block"]).get("mesh").vertices, before))
        assert _wait(app, lambda: len(acks) == 2)
        assert acks[1].payload["pose_receipt_status"] == "retired"
        assert controller._live_tasks[dropped[0].task_id].status == "succeeded"
        assert controller.state.selected_id == b["entity_id"]
        QTest.keyClick(window, Qt.Key_Z, Qt.ControlModifier | Qt.ShiftModifier)
        assert _wait(app, lambda: not np.array_equal(context.mm.dynamic_memory.get_block(b["block"]).get("mesh").vertices, before))
        history = controller._undo_session.history
        assert _wait(app, lambda: history.can_undo)

        for index, cancel_first in enumerate((True, False)):
            task_id = f"unrelated-{index}"
            unrelated = Future()
            monkeypatch.setitem(context.svc._task_registry, "test.unrelated", TaskSpec(
                lambda _task_id: unrelated, execution_mode="long", action_id="test.unrelated",
            ))
            terminal = {}

            def delay_terminal(event):
                if event.task_id == task_id and event.status == "cancelled":
                    terminal["cancel"] = event
                elif event.diagnostics.get("action_id") == POSE_PLAYBACK_ACTION and event.status == "succeeded":
                    terminal["pose"] = event
                else:
                    context.biz.on_result(event)

            context.svc.set_task_event_callback(delay_terminal)
            assert context.svc.receive_signal(task_id, "test.unrelated",
                                              request_context={"request_id": task_id})
            assert _wait(app, lambda: task_id in controller._live_tasks)
            QTest.keyClick(window, Qt.Key_Z, Qt.ControlModifier)
            assert history._move is not None
            controller.submit("task.cancel", {"task_id": task_id})
            assert _wait(app, lambda: set(terminal) == {"cancel", "pose"})
            order = ("cancel", "pose") if cancel_first else ("pose", "cancel")
            for item in order:
                context.biz.on_result(terminal[item])
                app.processEvents()
            context.svc.set_task_event_callback(context.biz.on_result)
            assert history.can_redo
            QTest.keyClick(window, Qt.Key_Y, Qt.ControlModifier)
            assert _wait(app, lambda: history.can_undo and history.undo_label == "移动 B.stl")
            assert controller._live_tasks[task_id].status == "cancelled"

        controller.set_model_visible(a["block"], False)
        viewport = window._viewport
        style = viewport.interactor.iren.style
        camera_before = viewport.camera_state()
        style.InvokeEvent("StartInteractionEvent")
        viewport.interactor.renderer.GetActiveCamera().Azimuth(15)
        style.InvokeEvent("EndInteractionEvent")
        assert history.can_undo and len(history.records) > 1
        QTest.keyClick(window, Qt.Key_Z, Qt.ControlModifier)
        assert not a["visible"]
        assert viewport.camera_state() == camera_before

        block = context.mm.dynamic_memory.get_block(b["block"])

        def set_center_x(x):
            window._request_pca()
            assert _wait(app, lambda: window._pca_cache == block.get("pca"))
            window._on_edit_pca()
            dialog = window._pose_dialog
            dialog._center_spins[0].setValue(x)
            dialog.accept()
            window.activateWindow()
            assert _wait(app, lambda: block.get("pca")["center"][0] == x and not history.pending)

        set_center_x(0)
        original_mesh = block.get("mesh").vertices.copy()
        original_pca = block.get("pca")
        set_center_x(1_000_000)
        far_mesh = block.get("mesh").vertices.copy()
        far_pca = block.get("pca")
        QTest.keyClick(window, Qt.Key_Z, Qt.ControlModifier)
        assert _wait(app, lambda: block.get("pca") == original_pca and history.can_redo)
        assert np.array_equal(block.get("mesh").vertices, original_mesh)
        QTest.keyClick(window, Qt.Key_Y, Qt.ControlModifier)
        assert _wait(app, lambda: block.get("pca") == far_pca and history.can_undo)
        assert np.array_equal(block.get("mesh").vertices, far_mesh)
        QTest.keyClick(window, Qt.Key_Z, Qt.ControlModifier)
        assert _wait(app, lambda: block.get("pca") == original_pca and history.can_redo)

        controller.set_model_visible(a["block"], True)
        controller.set_model_visible(a["block"], False)
        store = context.svc._model_transform._pose_history
        monkeypatch.setattr(store, "_snapshot_budget_bytes", 0)
        version = block.version
        set_center_x(1_000_000)
        assert block.version == version + 1
        assert "本次无法撤销" in window.statusBar().currentMessage()
        assert history.undo_label == "隐藏 A.stl"
        QTest.keyClick(window, Qt.Key_Z, Qt.ControlModifier)
        assert a["visible"] and block.get("pca")["center"][0] == 1_000_000
    finally:
        window.close()
        app.processEvents()
        context.throttle.stop()
        context.svc.stop()
        context.log_svc.close()

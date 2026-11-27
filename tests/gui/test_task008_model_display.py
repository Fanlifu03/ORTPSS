"""TASK-008 model display lifecycle regressions."""

from time import monotonic, sleep

import numpy as np
import pytest
import trimesh
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

from interaction.gui import main_window
from interaction.gui.preview_window_session import create_workbench_window
from main import build_app_context
from service.execution.one_shot_compute.model_memory_budget import GIB, MemorySample


def _wait(app, predicate, timeout=20):
    end = monotonic() + timeout
    while monotonic() < end:
        app.processEvents()
        if predicate():
            return True
        sleep(.01)
    return False


def test_overwrite_undo_paused_display_then_user_retry(monkeypatch, tmp_path):
    app = QApplication.instance() or QApplication([])
    if app.platformName() == "offscreen":
        pytest.skip("The test verifies real VTK frame completion")
    monkeypatch.setattr(main_window, "QSettings", lambda *_: QSettings(
        str(tmp_path / "task008-settings.ini"), QSettings.Format.IniFormat))
    context = build_app_context(max_workers=2)
    window = create_workbench_window(context, mode="normal")
    window.show()
    controller = window._controller
    path = tmp_path / "same.stl"

    def import_box(extents, *, wait_for_frame=True):
        trimesh.creation.box(extents=extents).export(path)
        request = controller.submit("import.workpiece", {"path": str(path)})
        assert _wait(app, lambda: request in controller._live_tasks and
                     controller._live_tasks[request].status in {"succeeded", "failed"})
        task = controller._live_tasks[request]
        assert task.status == "succeeded"
        block_id = task.diagnostics["block"]
        assert _wait(app, lambda: window._viewport.has_model(block_id))
        if wait_for_frame:
            assert _wait(app, lambda: window._model_display._models[block_id].notice.state == "displayed")
        return block_id

    try:
        viewport = window._viewport
        with monkeypatch.context() as delayed_frame:
            delayed_frame.setattr(viewport.plotter, "render", lambda: None)
            block_id = import_box((1, 2, 3), wait_for_frame=False)
            assert window._model_display._models[block_id].notice.state == "pending"
            assert context.svc._model_content.diagnostics()["pending_display_bytes"] > 0
        viewport.render()
        assert _wait(app, lambda: window._model_display._models[block_id].notice.state == "displayed")
        assert context.svc._model_content.diagnostics()["pending_display_bytes"] == 0
        block = context.mm.dynamic_memory.get_block(block_id)
        actor_a = window._viewport._models[block_id]["actor"]
        assert actor_a.GetVisibility()
        import_box((4, 5, 6))
        actor_b = window._viewport._models[block_id]["actor"]
        assert actor_b is not actor_a
        assert window._viewport.plotter.render_window is not None

        low = MemorySample(32 * GIB, 1 * GIB, 1 * GIB, 40 * GIB, "low",
                           valid_fields=("T", "A", "K"))
        high = MemorySample(32 * GIB, 24 * GIB, 30 * GIB, 40 * GIB, "high",
                            valid_fields=("T", "A", "K"))
        context.svc._model_content._memory_sampler = lambda: low
        conversions = []
        original_install = window._install_model_geometry

        def count_conversion(*args, **kwargs):
            conversions.append(1)
            return original_install(*args, **kwargs)

        monkeypatch.setattr(window, "_install_model_geometry", count_conversion)
        history = controller._undo_session.history
        with monkeypatch.context() as delayed_frame:
            delayed_frame.setattr(viewport.plotter, "render", lambda: None)
            controller._undo_session.move("undo")
            assert _wait(app, lambda: history._move is None and block.version >= 3)
            entity = controller.state.entities[f"live:{block_id}"]
            assert entity["visible"] and controller._tree._items[entity["entity_id"]]
            assert block.get("mesh").extents == pytest.approx((1, 2, 3))
            assert not actor_b.GetVisibility() and not actor_b.GetPickable()
            assert not viewport.has_model(block_id)
            assert viewport._pick_identity(actor_b) is None
            assert viewport._withdraw_cover is not None and viewport._withdraw_cover.isVisible()
            assert not conversions
            assert history.cursor == 1 and len(history.records) == 2
        viewport.render()
        assert _wait(app, lambda: viewport._withdraw_cover is None)
        assert not conversions

        context.svc._model_content._memory_sampler = lambda: high
        window._model_display.retry(block=block_id)
        assert _wait(app, lambda: window._model_display._models[block_id].notice.state == "displayed")
        current = window._viewport._models[block_id]["actor"]
        assert current.GetVisibility()
        assert np.subtract(current.GetBounds()[1::2], current.GetBounds()[::2]) == pytest.approx((1, 2, 3))
        assert history.cursor == 1 and len(history.records) == 2
        assert len(conversions) == 1
    finally:
        window.close()
        app.processEvents()
        context.throttle.stop()
        context.svc.stop()
        context.log_svc.close()

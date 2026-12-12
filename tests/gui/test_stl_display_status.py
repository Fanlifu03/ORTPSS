"""Regressions for rendering complete live meshes and recovering a deferred draw."""

import numpy as np
import pytest

from core.contracts.model_messages import ModelUpdated


@pytest.fixture
def live_window(monkeypatch, tmp_path):
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication

    from interaction.gui import main_window
    from interaction.gui.preview_window_session import create_workbench_window
    from main import build_app_context

    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(
        main_window, "QSettings", lambda *_: QSettings(str(tmp_path / "window.ini"), QSettings.IniFormat),
    )
    context = build_app_context(max_workers=2)
    window = create_workbench_window(context, mode="normal")
    try:
        assert window._viewport.plotter is not None
        yield window
    finally:
        window.close()
        app.processEvents()
        context.throttle.stop()
        context.svc.stop()
        context.log_svc.close()


def _display(window, mesh, version):
    result = ModelUpdated(
        "workpiece", "workpiece.stl", version, mesh,
        workpiece_frame_id="workpiece-frame", source_path="workpiece.stl",
    )
    window._on_display_gui(result)
    return result


def test_large_live_model_actor_has_every_original_face(live_window):
    import trimesh

    window = live_window
    mesh = trimesh.creation.icosphere(subdivisions=7)
    assert len(mesh.faces) == 327_680
    result = _display(window, mesh, 1)

    actor = window._viewport.plotter.renderer.actors[f"model_{result.block}"]
    displayed = actor.mapper.dataset
    assert displayed.n_cells == len(mesh.faces)
    np.testing.assert_array_equal(displayed.points, mesh.vertices)
    np.testing.assert_array_equal(displayed.regular_faces, mesh.faces)


def test_failed_draw_removes_stale_actor_and_retries_latest_revision(live_window, monkeypatch):
    import trimesh

    window = live_window
    viewport = window._viewport
    mesh = trimesh.creation.box()
    _display(window, mesh, 1)
    original_add_mesh = viewport.add_mesh

    def fail_draw(*_args, **_kwargs):
        raise RuntimeError("simulated draw failure")

    monkeypatch.setattr(viewport, "add_mesh", fail_draw)
    second = _display(window, mesh, 2)
    assert not viewport.has_model(second.block)
    assert f"model_{second.block}" not in viewport.plotter.renderer.actors
    assert window._controller._projection_target() == (
        second.block, second.source, second.version, second.workpiece_frame_id, second.source_path,
    )

    monkeypatch.setattr(viewport, "add_mesh", lambda *_args, **_kwargs: None)
    latest_mesh = trimesh.creation.icosphere(subdivisions=1)
    latest = _display(window, latest_mesh, 3)
    window._on_display_gui(second)

    monkeypatch.setattr(viewport, "add_mesh", original_add_mesh)
    window._retry_model_draws()
    displayed = viewport.plotter.renderer.actors[f"model_{latest.block}"].mapper.dataset
    np.testing.assert_array_equal(displayed.regular_faces, latest_mesh.faces)
    assert window._current_block == latest.block
    assert window._controller._projection_target()[2] == latest.version
    assert not window._pending_model_draws


def test_visible_window_retries_failed_draw_and_close_stops_retry_timer(live_window, monkeypatch):
    from PySide6.QtTest import QTest
    import trimesh

    window = live_window
    viewport = window._viewport
    window.show()
    QTest.qWait(30)
    original_add_mesh = viewport.add_mesh
    attempts = []
    def flaky(*args, **kwargs):
        attempts.append(1)
        if len(attempts) == 1:
            raise RuntimeError("temporary viewport failure")
        return original_add_mesh(*args, **kwargs)
    monkeypatch.setattr(viewport, "add_mesh", flaky)
    result = _display(window, trimesh.creation.icosphere(subdivisions=1), 7)
    assert result.block in window._pending_model_draws
    QTest.qWait(700)
    assert len(attempts) == 2
    assert result.block not in window._pending_model_draws
    actor = viewport.plotter.renderer.actors[f"model_{result.block}"]
    np.testing.assert_array_equal(actor.mapper.dataset.regular_faces, result.mesh.faces)

    def persistent_failure(*_args, **_kwargs):
        raise RuntimeError("viewport remains unavailable")
    monkeypatch.setattr(viewport, "add_mesh", persistent_failure)
    pending = _display(window, trimesh.creation.box(), 8)
    assert pending.block in window._pending_model_draws
    assert window._model_draw_retry_timer.isActive()
    window.close()
    assert not window._model_draw_retry_timer.isActive()
    assert not window._model_draw_retries
    QTest.qWait(250)

"""Native Qt/VTK checks for the second phase of workbench history."""
from time import monotonic, sleep

import pytest
import trimesh
from PySide6.QtCore import QPoint, QPointF, QSettings, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QStyle, QStyleOptionSlider

from core.contracts.model_messages import ModelUpdated
from interaction.gui import main_window
from interaction.gui.preview_window_session import create_workbench_window
from main import build_app_context, build_preview_context


def _wait(app, predicate, timeout=10):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        app.processEvents()
        if predicate():
            return
        sleep(.01)
    assert predicate()


@pytest.fixture
def workbench(monkeypatch, tmp_path):
    app = QApplication.instance() or QApplication([])
    if app.platformName() == "offscreen":
        pytest.skip("Native VTK camera and actor picking require a window")
    monkeypatch.setenv("ORTPSS_RELEASE_PROP_PICKING", "1")
    monkeypatch.setattr(main_window, "QSettings", lambda _org, name: QSettings(
        str(tmp_path / f"{name}.ini"), QSettings.Format.IniFormat,
    ))
    context = build_app_context(max_workers=2)
    window = create_workbench_window(context, mode="normal")
    window.show()
    window.activateWindow()
    QTest.qWait(100)
    try:
        yield app, context, window
    finally:
        if not window._closing:
            window.close()
        app.processEvents()
        context.throttle.stop()
        context.svc.stop()
        context.log_svc.close()


def _import(window, path, x):
    mesh = trimesh.creation.box()
    mesh.apply_translation((x, 0, 0))
    mesh.export(path)
    return window._controller.submit("import.workpiece", {"path": str(path)})


def _click_tree(window, entity):
    panel = window._controller._tree
    point = panel.tree.visualItemRect(panel._items[entity["entity_id"]]).center()
    QTest.mouseClick(panel.tree.viewport(), Qt.MouseButton.LeftButton, pos=point)


def _shortcut(window, redo=False):
    QTest.keyClick(window, Qt.Key_Y if redo else Qt.Key_Z, Qt.KeyboardModifier.ControlModifier)


def _drag_camera(window, *, cancel=False):
    plotter = window._viewport.plotter
    center = plotter.rect().center()
    QTest.mousePress(plotter, Qt.MouseButton.LeftButton, pos=center)
    QTest.mouseMove(plotter, center + QPoint(43, 22))
    if cancel:
        QTest.keyClick(plotter, Qt.Key_Escape)
    else:
        QTest.mouseMove(plotter, center + QPoint(59, 37))
    QTest.mouseRelease(plotter, Qt.MouseButton.LeftButton, pos=center + QPoint(59, 37))


def _wheel(plotter, delta=120, phase=Qt.ScrollPhase.NoScrollPhase):
    point = plotter.rect().center()
    QApplication.sendEvent(plotter, QWheelEvent(
        QPointF(point), QPointF(plotter.mapToGlobal(point)), QPoint(), QPoint(0, delta),
        Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier, phase, False,
    ))


def _history(window):
    return window._controller._undo_session.history


def _assert_camera(viewport, expected):
    for actual, saved in zip(viewport.camera_state(), expected, strict=True):
        assert actual == pytest.approx(saved, rel=1e-12, abs=1e-12)


def test_native_drag_and_wheel_are_one_step_and_preserve_input_order(workbench, tmp_path):
    app, _, window = workbench
    controller = window._controller
    _import(window, tmp_path / "A.stl", 0)
    _wait(app, lambda: controller.state.selected_id and not _history(window).pending
          and any(model.notice.state == "displayed" for model in window._model_display._models.values()))
    entity = controller.state.entities[controller.state.selected_id]
    viewport = window._viewport
    history = _history(window)
    before = viewport.camera_state()
    controller.set_model_visible(entity["block"], False)
    count = len(history.records)
    _drag_camera(window)
    after = viewport.camera_state()
    assert after != before and len(history.records) == count + 1
    assert history.undo_label == "旋转视图"
    _shortcut(window)
    _assert_camera(viewport, before)
    assert not entity["visible"]
    _shortcut(window)
    assert entity["visible"]
    _assert_camera(viewport, before)
    _shortcut(window, redo=True)
    _shortcut(window, redo=True)
    assert not entity["visible"]
    _assert_camera(viewport, after)
    count = len(history.records)
    _drag_camera(window, cancel=True)
    _assert_camera(viewport, after)
    assert len(history.records) == count and not history.pending

    controller.set_model_visible(entity["block"], True)
    count = len(history.records)
    for _ in range(3):
        _wheel(viewport.plotter)
    assert len(history.records) == count and history.pending
    _wait(app, lambda: len(history.records) == count + 1)
    assert history.undo_label == "缩放视图"
    zoomed = viewport.camera_state()
    assert zoomed != after
    _shortcut(window)
    _assert_camera(viewport, after)
    _shortcut(window, redo=True)
    _assert_camera(viewport, zoomed)

    _wheel(viewport.plotter, 0, Qt.ScrollPhase.ScrollBegin)
    _wheel(viewport.plotter, 120, Qt.ScrollPhase.ScrollUpdate)
    _wheel(viewport.plotter, 0, Qt.ScrollPhase.ScrollEnd)
    assert not history.pending and history.undo_label == "缩放视图"
    controller.set_model_visible(entity["block"], False)
    assert [row.label for row in history.records[-2:]] == ["缩放视图", "隐藏 A.stl"]
    controller.set_model_visible(entity["block"], True)
    zoomed = viewport.camera_state()
    _wheel(viewport.plotter)
    assert history.pending
    _shortcut(window)
    _assert_camera(viewport, zoomed)
    assert not history.pending and history.redo_label == "缩放视图"
    _shortcut(window, redo=True)
    fitted_from = viewport.camera_state()
    window._action_registry.actions["view.fit"].trigger()
    assert history.undo_label == "适配视图"
    _shortcut(window)
    _assert_camera(viewport, fitted_from)


def test_selection_slider_and_window_isolation(workbench, tmp_path):
    app, context, window = workbench
    controller = window._controller
    history = _history(window)
    _import(window, tmp_path / "A.stl", -2)
    _wait(app, lambda: len(controller.state.entities) == 1 and not history.pending)
    _import(window, tmp_path / "B.stl", 2)
    _wait(app, lambda: len(controller.state.entities) == 2 and not history.pending)
    a, b = list(controller.state.entities.values())
    assert history.cursor == 2
    _click_tree(window, a)
    assert history.cursor == 3 and controller.state.selected_id == a["entity_id"]
    _click_tree(window, a)
    assert history.cursor == 3

    view = window._viewport
    plotter = view.plotter
    # Fit both actors into a known top view and pick the center of B's top face.
    plotter.camera_position = [(0, 0, 13), (0, 0, 0), (0, 1, 0)]
    plotter.renderer.ResetCameraClippingRange()
    plotter.render()
    renderer = plotter.renderer
    renderer.SetWorldPoint(2, 0, .5, 1)
    renderer.WorldToDisplay()
    x, y, _ = renderer.GetDisplayPoint()
    scale = plotter.devicePixelRatioF()
    point = QPoint(round(x / scale), plotter.height() - round(y / scale) - 1)
    QTest.mouseClick(plotter, Qt.MouseButton.LeftButton, pos=point)
    assert controller.state.selected_id == b["entity_id"] and history.cursor == 4
    assert [row.label for row in history.records[-2:]] == ["选择 A.stl", "选择 B.stl"]
    _shortcut(window)
    assert controller.state.selected_id == a["entity_id"] and history.cursor == 3
    _shortcut(window, redo=True)
    assert controller.state.selected_id == b["entity_id"] and history.cursor == 4
    controller._tree.set_entities(list(controller.state.entities.values()))
    assert controller._tree.tree.currentItem() is controller._tree._items[b["entity_id"]]
    controller._tree.search.setFocus()
    _shortcut(window)
    assert history.cursor == 4
    window._action_registry.actions["view.reset_layout"].trigger()
    assert history.cursor == 4 and controller.state.selected_id == b["entity_id"]
    search = controller._tree.search
    search.setFocus()
    QTest.keyClicks(search, "A.stl")
    assert history.pending and history.cursor == 4
    QTest.keyClick(search, Qt.Key_Escape)
    assert not search.text() and not history.pending and history.cursor == 4
    QTest.keyClicks(search, "A.stl")
    QTest.keyClick(search, Qt.Key_Return)
    assert not history.pending and history.undo_label == "筛选工程资源"
    plotter.setFocus()
    _shortcut(window)
    assert not search.text() and history.cursor == 4

    controller._layers.set_defect_annotations(point_summary="1")
    slider = controller._layers._defect_sliders["point"]
    _wait(app, slider.isVisible)
    option = QStyleOptionSlider()
    slider.initStyleOption(option)
    handle = slider.style().subControlRect(
        QStyle.ComplexControl.CC_Slider, option, QStyle.SubControl.SC_SliderHandle, slider,
    ).center()
    QTest.mousePress(slider, Qt.MouseButton.LeftButton, pos=handle)
    QTest.mouseMove(slider, QPoint(slider.width() * 3 // 4, handle.y()))
    QTest.mouseMove(slider, QPoint(slider.width() // 3, handle.y()))
    assert history.cursor == 4 and history.pending
    QTest.mouseRelease(slider, Qt.MouseButton.LeftButton, pos=QPoint(slider.width() // 3, handle.y()))
    value = slider.value()
    assert value < 100 and history.cursor == 5 and not history.pending
    _shortcut(window)
    assert slider.value() == 100
    assert controller._viewport.projection_opacity("point") == 1
    _shortcut(window, redo=True)
    assert slider.value() == value and controller._viewport.projection_opacity("point") == value / 100

    normal_steps = tuple(history.records)
    preview_context = build_preview_context()
    preview = create_workbench_window(preview_context, mode="preview")
    try:
        _wait(app, lambda: bool(preview._controller.state.entities))
        preview._controller.load_preview("empty")
        _wait(app, lambda: not preview._controller.state.entities)
        assert not _history(preview).records
        assert tuple(history.records) == normal_steps
    finally:
        preview.close()
        preview_context.log_svc.close()
    window.close()
    reopened = create_workbench_window(context, mode="normal")
    try:
        assert _history(reopened).cursor == 0 and not _history(reopened).records
    finally:
        reopened.close()


def test_late_import_does_not_overwrite_explicit_selection_or_camera(workbench, tmp_path):
    app, context, window = workbench
    controller = window._controller
    _import(window, tmp_path / "A.stl", -2)
    _wait(app, lambda: len(controller.state.entities) == 1 and not _history(window).pending)
    a = next(iter(controller.state.entities.values()))
    held = []

    def hold_new_model(result):
        if isinstance(result, ModelUpdated):
            held.append(result)
        else:
            window._forward_display(result)

    context.display.set_sink(hold_new_model)
    _import(window, tmp_path / "B.stl", 2)
    _wait(app, lambda: held and not _history(window).pending)
    _drag_camera(window)
    view = window._viewport.camera_state()
    _click_tree(window, a)
    window._forward_display(held[0])
    _wait(app, lambda: len(controller.state.entities) == 2)
    assert controller.state.selected_id == a["entity_id"]
    assert window._viewport.camera_state() == view
    assert [row.label for row in _history(window).records] == [
        "导入 A.stl", "导入 B.stl", "旋转视图",
    ]

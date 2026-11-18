"""Exercise the actual QVTK widget mouse handlers and the shared VTK style."""

import pytest


@pytest.fixture
def view(monkeypatch):
    from PySide6.QtWidgets import QApplication

    from interaction.gui.viewport_widget import ViewportWidget

    pytest.importorskip("pyvistaqt")
    monkeypatch.setenv("ORTPSS_RELEASE_PROP_PICKING", "1")
    app = QApplication.instance() or QApplication([])
    widget = ViewportWidget()
    widget.resize(480, 340)
    assert widget.plotter is not None and widget._interaction_style is not None
    # The event-dispatch test has a picker spy and does not require a GL context.
    if app.platformName() == "offscreen":
        monkeypatch.setattr(widget.plotter, "render", lambda: None)
        widget.plotter.iren.interactor.EnableRenderOff()
    widget.show()
    app.processEvents()
    ratio = widget.plotter.devicePixelRatioF()
    size = (round(widget.plotter.width() * ratio), round(widget.plotter.height() * ratio))
    widget.plotter.render_window.SetSize(*size)
    widget.plotter.iren.interactor.SetSize(*size)
    try:
        yield widget
    finally:
        widget.close()
        app.processEvents()


@pytest.mark.parametrize("pose_mode", [False, True])
def test_qvtk_press_drag_and_click_release_share_one_style(view, monkeypatch, pose_mode):
    import pyvista as pv
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    plotter = view.plotter
    actor = view.add_mesh(pv.Box(), source="part", block="block", reset_camera=False)
    plotter.camera.SetPosition(3, 4, 5)
    plotter.camera.SetFocalPoint(0, 0, 0)
    plotter.camera.SetViewUp(0, 0, 1)
    picks, selected, presses = [], [], []
    view.set_pick_callback(lambda *identity: selected.append(identity))
    monkeypatch.setattr(view, "_gizmo_press", lambda: presses.append(True) or False)

    def pick_scene_prop(position, renderer):
        picks.append((*position, renderer))
        return actor

    monkeypatch.setattr(view, "_pick_scene_prop", pick_scene_prop)
    style = plotter.iren.style
    camera_moves = []
    style.AddObserver("InteractionEvent", lambda *_: camera_moves.append(True))
    view.set_pose_edit_active(pose_mode)
    assert plotter.iren.style is style
    center = QPoint(150, 150)
    button = Qt.MouseButton.LeftButton
    camera = plotter.camera.GetPosition()
    QTest.mousePress(plotter, button, pos=center)
    click = view._left_click
    assert click is not None and not picks and len(presses) == 1
    assert click.threshold == (QApplication.startDragDistance() or 10) * plotter.devicePixelRatioF()
    QTest.mouseMove(plotter, center + QPoint(55, 30))
    assert click.dragged and camera_moves == [True] and not picks
    native = QApplication.platformName() != "offscreen"
    if native:
        assert plotter.camera.GetPosition() != camera
    QTest.mouseMove(plotter, center)
    QTest.mouseRelease(plotter, button, pos=center)
    assert view._left_click is None and not picks and not selected

    camera = plotter.camera.GetPosition()
    camera_moves.clear()
    release = center + QPoint(1, 0)
    QTest.mousePress(plotter, button, pos=center)
    second_click = view._left_click
    QTest.mouseMove(plotter, release)
    assert not picks and not camera_moves
    if native:
        assert plotter.camera.GetPosition() == camera
    QTest.mouseRelease(plotter, button, pos=release)
    assert len(presses) == 2 and selected == [("part", "block")] and len(picks) == 1, (
        second_click, picks, plotter.iren.interactor.GetSize(), plotter.iren.interactor.GetEventPosition(),
        plotter.renderer.GetSize(), plotter.iren.style.GetCurrentRenderer() == plotter.renderer,
    )
    assert picks[0][:2] == plotter.iren.interactor.GetEventPosition()
    assert abs(picks[0][0] - release.x() * plotter.devicePixelRatioF()) <= 1
    assert picks[0][2] is plotter.renderer
    view.set_pose_edit_active(False)
    assert plotter.iren.style is style


def test_replaced_actor_or_invalidated_click_cannot_pick(view, monkeypatch):
    import pyvista as pv
    from PySide6.QtCore import QEvent, QPoint, Qt
    from PySide6.QtGui import QFocusEvent
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    plotter = view.plotter
    view.add_mesh(pv.Box(), source="part", block="block", name="part")
    starts = []
    monkeypatch.setattr(view, "_pick_on_release", lambda *args: starts.append(args))
    point = QPoint(150, 150)
    for invalidate in (
        view.cancel_click_selection,
        lambda: QApplication.sendEvent(plotter, QFocusEvent(QEvent.Type.FocusOut)),
        lambda: QApplication.sendEvent(plotter, QEvent(QEvent.Type.Leave)),
        lambda: view.remove_model_block("block"),
    ):
        QTest.mousePress(plotter, Qt.MouseButton.LeftButton, pos=point)
        assert view._left_click is not None
        invalidate()
        QTest.mouseRelease(plotter, Qt.MouseButton.LeftButton, pos=point)
        assert not starts

    view.add_mesh(pv.Box(), source="part", block="block", name="part")
    style = plotter.iren.style
    observer = style.AddObserver("EndInteractionEvent", lambda *_: view.remove_model_block("block"))
    QTest.mouseClick(plotter, Qt.MouseButton.LeftButton, pos=point)
    style.RemoveObserver(observer)
    assert not view.has_model("block") and not starts


def test_overlay_identity_and_gizmo_owned_release(view, monkeypatch):
    import pyvista as pv
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest

    model = view.add_mesh(pv.Box(), source="part", block="block")
    overlay = view.add_overlay("defect", pv.Line())
    assert view._pick_identity(model) == ("part", "block")
    assert view._pick_identity(overlay) == ("defect", None)
    overlay.PickableOff()
    assert view._pick_identity(overlay) is None
    assert view._pick_identity(None) is None
    assert view._pick_identity(view.plotter.add_mesh(pv.Sphere())) is None

    calls = []
    view.set_pose_edit_active(True)
    monkeypatch.setattr(view, "_gizmo_press", lambda: True)
    monkeypatch.setattr(view, "_gizmo_release", lambda: calls.append("gizmo"))
    monkeypatch.setattr(view, "_pick_on_release", lambda *_: calls.append("pick"))
    QTest.mouseClick(view.plotter, Qt.MouseButton.LeftButton, pos=QPoint(120, 120))
    assert calls == ["gizmo"]
    assert view._left_click is None


def test_close_removes_the_viewport_move_observer(view):
    style = view._interaction_style
    assert style.HasObserver("MouseMoveEvent")
    view.close()
    assert view._interaction_style is None and not style.HasObserver("MouseMoveEvent")


def test_native_actor_selection_respects_depth_and_nonpickable_overlay(view):
    import pyvista as pv
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    if QApplication.platformName() == "offscreen":
        pytest.skip("Hardware prop picking requires a native OpenGL viewport")
    plotter = view.plotter
    view.add_mesh(pv.Box(bounds=(-1, 1, -1, 1, -1, 0)), source="back", name="back")
    view.add_mesh(pv.Box(bounds=(-1, 1, -1, 1, 1, 2)), source="front", name="front")
    overlay = view.add_overlay("defect", pv.Plane(center=(0, 0, 3), i_size=1.5, j_size=1.5))
    plotter.camera_position = [(0, 0, 12), (0, 0, 0), (0, 1, 0)]
    plotter.renderer.ResetCameraClippingRange()
    plotter.render()
    picked = []
    render_enabled_on_release = []
    iren = plotter.iren.interactor
    style = plotter.iren.style
    observer = style.AddObserver("EndInteractionEvent", lambda *_: render_enabled_on_release.append(iren.GetEnableRender()))
    view.set_pick_callback(lambda name, _: picked.append(name))
    center = QPoint(plotter.width() // 2, plotter.height() // 2)
    QTest.mouseClick(plotter, Qt.MouseButton.LeftButton, pos=center)
    overlay.PickableOff()
    QTest.mouseClick(plotter, Qt.MouseButton.LeftButton, pos=center)
    assert picked == ["defect", "front"]
    assert render_enabled_on_release == [False, False] and iren.GetEnableRender()
    view._release_picking = False
    QTest.mouseClick(plotter, Qt.MouseButton.LeftButton, pos=center)
    assert picked == ["defect", "front"]
    assert render_enabled_on_release[-1]
    style.RemoveObserver(observer)

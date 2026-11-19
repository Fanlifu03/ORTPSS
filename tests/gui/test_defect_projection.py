"""Exercise defect import, projection, overlay replacement and invalidation."""

from pathlib import Path
from time import monotonic, sleep

import pytest


def wait_for(app, predicate):
    deadline = monotonic() + 10
    while monotonic() < deadline:
        app.processEvents()
        if predicate():
            return
        sleep(0.01)
    pytest.fail("Expected workbench state did not arrive")


def test_defect_layer_child_uses_real_mouse_activation(monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    from interaction.gui.panels.workbench_panels import LayerPanel

    app = QApplication.instance() or QApplication([])
    panel = LayerPanel()
    selected = []
    panel.defect_annotation_activated.connect(selected.append)
    panel.set_defect_annotations("1/2 命中", "0/1 有效", [
        {"id": "point-1", "kind": "point", "status": "miss", "reason": "未命中几何体"},
        {"id": "loop-1", "kind": "contour", "status": "partial", "reason": "轮廓有缺口"},
    ])
    panel.resize(420, 260)
    panel.show()
    panel.defects.expandAll()
    QTest.qWait(20)
    item = panel.defects.topLevelItem(0).child(0)
    contour = panel.defects.topLevelItem(1).child(0)
    assert "未命中几何体" in item.text(0)
    assert "partial" in contour.text(0) and "轮廓有缺口" in contour.text(0)
    QTest.mouseClick(panel.defects.viewport(), Qt.MouseButton.LeftButton,
                     pos=panel.defects.visualItemRect(item).center())
    assert selected == ["point-1"]
    panel.close()


@pytest.mark.parametrize(("scene_name", "mesh_name", "hit_count", "contour_status"), [
    ("scene.json", "plane.stl", 2, "valid_closed"),
    ("cylinder_scene.json", "cylinder.stl", 3, "valid"),
])
def test_projection_and_stale_overlay(monkeypatch, tmp_path, scene_name, mesh_name, hit_count, contour_status):
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication

    from core.contracts.ui_messages import DEFECT_PROJECT_ACTION, RESOURCE_RELEASE_ACTION
    from interaction.gui import main_window
    from interaction.gui.defect_projection_dialog import SAMPLE_SCENE
    from interaction.gui.preview_window_session import create_workbench_window
    from main import build_app_context

    settings = QSettings(str(tmp_path / "workbench.ini"), QSettings.Format.IniFormat)
    monkeypatch.setattr(main_window, "QSettings", lambda *_: settings)
    app = QApplication.instance() or QApplication([])
    context = build_app_context(max_workers=2)
    window = create_workbench_window(context, mode="normal")
    controller = window._controller
    added, removed = {}, []
    # Keep real VTK geometry construction while avoiding native OpenGL picking in CI.
    monkeypatch.setattr(window._viewport, "add_overlay", lambda name, mesh, **_: added.setdefault(name, mesh))
    monkeypatch.setattr(window._viewport, "remove_overlay", lambda name: removed.append(added.pop(name)))
    try:
        manifest = SAMPLE_SCENE.with_name(scene_name)
        asset = SAMPLE_SCENE.with_name(mesh_name)
        controller.submit("import.workpiece", {"path": str(asset)})
        wait_for(app, lambda: controller._projection_target() is not None)
        block, _name, revision, frame, path = controller._projection_target()
        assert Path(path) == asset
        window._action_registry.actions[DEFECT_PROJECT_ACTION].trigger()
        dialog = controller._projection_dialog
        assert dialog.load_scene(manifest)
        assert str(len(dialog._scene["annotations"])) in controller._layers._empty.text()
        assert dialog.project.isEnabled()
        assert not dialog.image.pixmap().isNull()

        dialog.project.click()
        wait_for(app, lambda: controller._projection_result is not None and dialog.project.isEnabled())
        original = controller._projection_result
        assert original.mesh_revision == revision and original.workpiece_frame_id == frame
        assert f"{hit_count}/{hit_count}" in dialog.status.text()
        assert f"{hit_count}/{hit_count}" in controller._layers._empty.text()
        assert original.result["contours"][0]["status"] == contour_status
        assert sum(mesh.n_lines > 0 for mesh in added.values()) == 1
        assert sum(mesh.n_lines == 0 for mesh in added.values()) == hit_count
        assert controller._layers.defects.topLevelItemCount() == 2
        assert "命中" in controller._layers.defects.topLevelItem(0).text(0)
        dialog.hide()
        assert controller.select_projection_annotation("surface_projection_0")
        assert not dialog.isVisible()  # 3D picking selects the layer only; it never opens the editor.
        contour_actor = next(name for name, annotation_id in controller._viewport._projection_actors.items()
                             if annotation_id == original.result["contours"][0]["annotation_id"])
        assert controller.select_projection_annotation(contour_actor)
        assert not dialog.isVisible()  # Contour picking follows the same no-popup rule.
        controller._edit_projection_annotation("surface_projection_0")
        assert dialog.isVisible()  # Explicit child activation opens the existing annotation editor.

        unrelated_path = str(asset.with_name("unrelated.stl"))
        controller.record_live_model(unrelated_path, "unrelated")
        controller.record_projection_target("unrelated", "unrelated.stl", 1, "unrelated-frame", unrelated_path)
        controller.remove_live_model("unrelated")
        assert dialog._scene is not None
        assert controller._layers.defects.topLevelItemCount() == 2

        dialog.table.item(0, 5).setText("-1")
        assert not added
        assert controller._layers.defects.topLevelItem(0).childCount() == hit_count
        assert "待计算" in controller._layers.defects.topLevelItem(0).child(0).text(0)
        controller.handle_result(original)
        assert not added
        dialog.project.click()
        assert "超出原图" in dialog.status.text()
        dialog.table.item(0, 5).setText("321")
        dialog.project.click()
        wait_for(app, lambda: controller._projection_result is not None and dialog.project.isEnabled())
        dialog.project.click()
        wait_for(app, lambda: controller._projection_result is not None and dialog.project.isEnabled())
        assert len(added) == hit_count + 1 and len(removed) == 2 * (hit_count + 1)

        transform = [1, 0, 0, 12, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]
        controller.submit("model.transform", {"block": block, "matrix": transform})
        wait_for(app, lambda: controller._projection_target()[2] > revision)
        assert not added and not dialog.project.isEnabled()
        assert "已失效" in dialog.status.text()
        assert controller._layers._empty.text() == controller._layer_state
        assert not dialog.load_scene(manifest)
        assert dialog._scene is None
        assert not dialog.project.isEnabled()

        controller.submit(RESOURCE_RELEASE_ACTION, {"block": block})
        wait_for(app, lambda: controller._projection_target() is None)
        assert controller._projection_dialog is None
        assert controller._layers.defects.topLevelItemCount() == 0
        assert "未载入缺陷场景" in controller._layers._empty.text()
        controller.submit("import.workpiece", {"path": str(asset)})
        wait_for(app, lambda: controller._projection_target() is not None)
        assert controller._projection_dialog is None
        assert controller._layers.defects.topLevelItemCount() == 0
        assert "尚未载入缺陷场景" in controller._layers._empty.text()
        assert controller._projection_target()[2] == revision
        assert controller._projection_target()[3] != frame
        controller.handle_result(original)
        assert not added
    finally:
        window.close()
        app.processEvents()
        context.throttle.stop()
        context.svc.stop()
        context.log_svc.close()


def test_projection_state_is_isolated_by_workpiece_frame(monkeypatch, tmp_path):
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication, QFileDialog

    from core.contracts.ui_messages import DEFECT_IMPORT_ACTION, DEFECT_PROJECT_ACTION, RESOURCE_RELEASE_ACTION
    from interaction.gui import main_window
    from interaction.gui.defect_projection_dialog import DefectProjectionDialog, SAMPLE_SCENE
    from interaction.gui.preview_window_session import create_workbench_window
    from main import build_app_context

    settings = QSettings(str(tmp_path / "workbench.ini"), QSettings.Format.IniFormat)
    monkeypatch.setattr(main_window, "QSettings", lambda *_: settings)
    app = QApplication.instance() or QApplication([])
    context = build_app_context(max_workers=2)
    window = create_workbench_window(context, mode="normal")
    controller = window._controller
    try:
        plane = SAMPLE_SCENE.with_name("plane.stl")
        cylinder = SAMPLE_SCENE.with_name("cylinder.stl")
        controller.submit("import.workpiece", {"path": str(plane)})
        wait_for(app, lambda: controller._projection_target() is not None)
        plane_block, _name, _revision, plane_frame, plane_path = controller._projection_target()
        assert Path(plane_path) == plane
        window._action_registry.actions[DEFECT_PROJECT_ACTION].trigger()
        plane_dialog = controller._projection_dialog
        assert plane_dialog.load_scene(SAMPLE_SCENE.with_name("scene.json"))
        plane_dialog.project.click()
        wait_for(app, lambda: controller._projection_result is not None and plane_dialog.project.isEnabled())
        plane_result = controller._projection_result
        assert plane_result.workpiece_frame_id == plane_frame
        assert controller._layers.defects.topLevelItemCount() == 2

        controller.submit("import.workpiece", {"path": str(cylinder)})
        wait_for(app, lambda: controller._projection_target() is not None
                 and controller._projection_target()[3] != plane_frame)
        cylinder_block, _name, _revision, cylinder_frame, cylinder_path = controller._projection_target()
        assert Path(cylinder_path) == cylinder
        assert controller._layers.defects.topLevelItemCount() == 0
        with monkeypatch.context() as chooser:
            chooser.setattr(DefectProjectionDialog, "choose_scene", lambda self: self.load_scene(SAMPLE_SCENE))
            window._action_registry.actions[DEFECT_IMPORT_ACTION].trigger()
        cylinder_dialog = controller._projection_dialog
        assert cylinder_dialog._scene is None
        assert controller._layers.defects.topLevelItemCount() == 0
        assert "未载入缺陷场景" in controller._layers._empty.text()

        assert cylinder_dialog.load_scene(SAMPLE_SCENE.with_name("cylinder_scene.json"))
        cylinder_dialog.project.click()
        wait_for(app, lambda: controller._projection_result is not None and cylinder_dialog.project.isEnabled())
        cylinder_result = controller._projection_result
        assert cylinder_result.workpiece_frame_id == cylinder_frame
        assert controller._layers.defects.topLevelItemCount() == 2

        controller.select_live_model(plane_block)
        assert controller._projection_result == plane_result
        assert controller._layers.defects.topLevelItemCount() == 2
        controller.select_live_model(cylinder_block)
        assert controller._projection_result == cylinder_result
        assert controller._layers.defects.topLevelItemCount() == 2

        controller.select_live_model(plane_block)
        plane_scene = plane_dialog._scene
        with monkeypatch.context() as chooser:
            chooser.setattr(QFileDialog, "getOpenFileName", lambda *args, **kwargs: (
                str(SAMPLE_SCENE.with_name("cylinder_scene.json")), "JSON (*.json)"))
            assert not plane_dialog.choose_scene()
        assert "不匹配" in plane_dialog.status.text()

        with monkeypatch.context() as chooser:
            def switch_during_file_picker(*args, **kwargs):
                controller.select_live_model(cylinder_block)
                return str(SAMPLE_SCENE.with_name("scene.json")), "JSON (*.json)"

            chooser.setattr(QFileDialog, "getOpenFileName", switch_during_file_picker)
            plane_dialog.choose_scene()
        assert controller._projection_result == cylinder_result
        assert plane_dialog._scene is plane_scene
        assert controller._layers.defects.topLevelItemCount() == 2
        controller.select_live_model(plane_block)
        assert controller._projection_result == plane_result
        assert plane_dialog._scene is plane_scene
        controller.select_live_model(cylinder_block)
        assert controller._projection_result == cylinder_result

        controller.submit(RESOURCE_RELEASE_ACTION, {"block": plane_block})
        wait_for(app, lambda: f"live:{plane_block}" not in controller.state.entities)
        assert controller._projection_result == cylinder_result
        assert cylinder_dialog._scene is not None
        assert controller._layers.defects.topLevelItemCount() == 2

        controller.submit("import.workpiece", {"path": str(plane)})
        wait_for(app, lambda: controller._projection_target() is not None
                 and controller._projection_target()[3] not in (plane_frame, cylinder_frame))
        assert controller._layers.defects.topLevelItemCount() == 0
        controller.handle_result(plane_result)
        assert controller._layers.defects.topLevelItemCount() == 0
        assert controller._projection_result is None
    finally:
        window.close()
        app.processEvents()
        context.throttle.stop()
        context.svc.stop()
        context.log_svc.close()

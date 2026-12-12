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
        assert dialog.table.item(0, 7).text() == ""
        assert not any(dialog.table.item(row, 1) is not None
                       and dialog.table.item(row, 1).text().startswith("线段采样")
                       for row in range(dialog.table.rowCount()))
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

        if scene_name == "scene.json":
            for row in range(dialog._input_row_count()):
                if dialog._text(row, 0) == "outline":
                    dialog.table.item(row, 0).setText("new")
            group = controller._layers.defects.topLevelItem(1)
            assert group.childCount() == 1
            assert "待计算" in group.child(0).text(0) and "new" in group.child(0).text(0)
            dialog.project.click()
            wait_for(app, lambda: controller._projection_result is not None and dialog.project.isEnabled())
            group = controller._layers.defects.topLevelItem(1)
            assert "1/1 有效" in group.text(0) and group.childCount() == 1
            assert "new" in group.child(0).text(0) and "valid_closed" in group.child(0).text(0)
            # An invalid in-progress coordinate keeps the draft visible as pending.
            dialog.table.item(0, 5).setText("-1")
            group = controller._layers.defects.topLevelItem(1)
            assert "待计算" in group.child(0).text(0) and "new" in group.child(0).text(0)
            dialog.table.item(0, 5).setText("321")
            dialog.project.click()
            wait_for(app, lambda: controller._projection_result is not None and dialog.project.isEnabled())

        transform = [1, 0, 0, 12, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]
        controller.submit("model.transform", {"block": block, "matrix": transform})
        wait_for(app, lambda: controller._projection_target()[2] > revision)
        assert not added and not dialog.project.isEnabled()
        assert "已失效" in dialog.status.text()
        assert controller._layers._empty.text() == controller._layer_state
        # A stale binding makes the draft non-runnable, but preserves the authored
        # scene so it can be recovered after loading a matching mesh revision.
        stale_scene = dialog._scene
        assert stale_scene is not None
        stale_annotations = dialog._annotations()
        stale_camera = dict(stale_scene["camera"])
        stale_image = dict(stale_scene["image"])
        assert not dialog.load_scene(manifest)
        assert dialog._scene is stale_scene
        assert dialog._annotations() == stale_annotations
        assert dialog._scene["camera"] == stale_camera
        assert dialog._scene["image"] == stale_image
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
        if scene_name == "scene.json":
            window._action_registry.actions[DEFECT_PROJECT_ACTION].trigger()
            deleting = controller._projection_dialog
            assert deleting is not None and deleting.load_scene(manifest)
            for row in range(deleting._input_row_count() - 1, -1, -1):
                if deleting._text(row, 1) == "contour":
                    deleting.table.setCurrentCell(row, 0)
                    deleting._delete_row()
            deleting.project.click()
            wait_for(app, lambda: controller._projection_result is not None and deleting.project.isEnabled())
            assert deleting._sample_start is not None
            deleting.table.setCurrentCell(0, 0)
            deleting._delete_row()
            assert deleting.table.rowCount() == 1
            assert [item["id"] for item in deleting._annotations()] == ["off_axis"]
            deleting.project.click()
            wait_for(app, lambda: controller._projection_result is not None and deleting.project.isEnabled())
            assert tuple(deleting.table.item(0, col).text() for col in (7, 8, 9)) == (
                "35.000", "20.000", "0.000")
            deleting.close()
    finally:
        window.close()
        app.processEvents()
        context.throttle.stop()
        context.svc.stop()
        context.log_svc.close()


def test_projection_state_is_isolated_by_workpiece_frame(monkeypatch, tmp_path):
    from PySide6.QtCore import QSettings
    from PySide6.QtCore import Qt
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
        plane_dialog._add_row("point")
        miss_row = plane_dialog.table.rowCount() - 1
        plane_dialog.table.item(miss_row, 5).setText("0")
        plane_dialog.table.item(miss_row, 6).setText("0")
        plane_dialog.project.click()
        wait_for(app, lambda: controller._projection_result is not None and plane_dialog.project.isEnabled())
        plane_result = controller._projection_result
        assert plane_result.workpiece_frame_id == plane_frame
        assert controller._layers.defects.topLevelItemCount() == 2
        by_id = {point["annotation_id"]: point for point in plane_result.result["points"]}
        assert by_id["point-1"]["status"] == "miss"
        assert by_id["point-1"]["workpiece_xyz_mm"] is None
        hit_row = next(row for row in range(plane_dialog.table.rowCount())
                       if plane_dialog.table.item(row, 0).text() == "off_axis")
        assert tuple(plane_dialog.table.item(hit_row, column).text() for column in (7, 8, 9)) == (
            "35.000", "20.000", "0.000")
        miss_row = next(row for row in range(plane_dialog.table.rowCount())
                        if plane_dialog.table.item(row, 0).text() == "point-1")
        assert plane_dialog.table.columnSpan(miss_row, 7) == 3
        assert "前向无交点" in plane_dialog.table.item(miss_row, 7).text()
        sample_rows = [row for row in range(plane_dialog.table.rowCount())
                       if plane_dialog.table.item(row, 1).text().startswith("线段采样")]
        assert sample_rows
        assert plane_dialog.table.item(sample_rows[0], 7) is not None
        sample_row = sample_rows[0]
        assert plane_dialog.table.item(sample_row, 1).text()
        assert plane_dialog.table.item(sample_row, 2).text()
        sample = next(sample for contour in plane_result.result["contours"]
                      for ring in contour["rings"] for sample in ring["points"]
                      if 0 < sample.get("t", 0) < 1)
        assert tuple(plane_dialog.table.item(sample_row, column).text() for column in (5, 6)) == (
            f"{sample['pixel'][0]:.3f}", f"{sample['pixel'][1]:.3f}")
        assert all(not (plane_dialog.table.item(sample_row, column).flags() & Qt.ItemFlag.ItemIsEditable)
                   for column in range(3))
        assert plane_dialog.table.item(sample_row, 7).text()
        assert tuple(plane_dialog.table.item(sample_row, column).text() for column in (7, 8, 9)) == tuple(
            f"{value:.3f}" for value in sample["workpiece_xyz_mm"])
        outline = next(item for item in plane_dialog._annotations()
                       if item["kind"] == "contour")
        assert len(outline["rings"][0]["pixels"]) == 4
        vertex = next(row for row in range(plane_dialog.table.rowCount())
                      if plane_dialog.table.item(row, 1).text() == "contour")
        assert tuple(plane_dialog.table.item(vertex, column).text() for column in (7, 8, 9)) == (
            "-30.000", "-20.000", "0.000")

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


def test_brown_conrady_dialog_projects_original_pixels(monkeypatch, tmp_path):
    import json
    import numpy as np
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication

    from core.contracts.ui_messages import DEFECT_PROJECT_ACTION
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
    try:
        mesh_path = SAMPLE_SCENE.with_name("plane.stl").resolve()
        image_path = SAMPLE_SCENE.with_name("scene.png").resolve()
        controller.submit("import.workpiece", {"path": str(mesh_path)})
        wait_for(app, lambda: controller._projection_target() is not None)
        window._action_registry.actions[DEFECT_PROJECT_ACTION].trigger()
        dialog = controller._projection_dialog

        scene = json.loads(SAMPLE_SCENE.with_name("scene.json").read_text(encoding="utf-8"))
        coefficients = [0.12, -0.03, 0.004, -0.002, 0.01]
        xyz = np.array([35.0, -20.0, 0.0])
        transform = np.asarray(scene["camera"]["T_camera_from_workpiece"], float)
        camera_point = transform[:3, :3] @ xyz + transform[:3, 3]
        x, y = camera_point[0] / camera_point[2], camera_point[1] / camera_point[2]
        k1, k2, p1, p2, k3 = coefficients
        r2 = x*x + y*y
        radial = 1 + k1*r2 + k2*r2*r2 + k3*r2*r2*r2
        xd = x*radial + 2*p1*x*y + p2*(r2 + 2*x*x)
        yd = y*radial + p1*(r2 + 2*y*y) + 2*p2*x*y
        camera_matrix = np.asarray(scene["camera"]["K"], float)
        pixel = [float(camera_matrix[0, 0]*xd + camera_matrix[0, 2]),
                 float(camera_matrix[1, 1]*yd + camera_matrix[1, 2])]
        scene["camera"]["distortion_model"] = "brown_conrady"
        scene["camera"].pop("distortion_coefficients", None)
        scene["camera"]["distortion"] = coefficients
        scene["annotations"] = [{"id":"authored","kind":"point","pixel":pixel}]
        scene["image"]["uri"] = str(image_path)
        scene["mesh"]["uri"] = str(mesh_path)
        scene_path = tmp_path / "brown-scene.json"
        scene_path.write_text(json.dumps(scene), encoding="utf-8")

        assert dialog.load_scene(scene_path)
        assert dialog.distortion_model.currentData() == "brown_conrady"
        assert json.loads(dialog.distortion_coefficients.text()) == coefficients
        dialog.project.click()
        wait_for(app, lambda: controller._projection_result is not None and dialog.project.isEnabled())
        result = controller._projection_result.result["points"][0]
        assert np.linalg.norm(np.asarray(result["workpiece_xyz_mm"]) - xyz) <= 1e-6
        assert result["pixel"] == pixel

        dialog.distortion_coefficients.setText("[0, 0, 0, 0, 0]")
        assert controller._projection_result is None
        assert dialog.table.item(0, 7).text() == ""
        dialog.project.click()
        wait_for(app, lambda: controller._projection_result is not None and dialog.project.isEnabled())
        zero_result = controller._projection_result.result["points"][0]
        assert np.linalg.norm(np.asarray(zero_result["workpiece_xyz_mm"]) - xyz) > 1e-3

        dialog.distortion_model.setCurrentIndex(dialog.distortion_model.findData("none"))
        assert controller._projection_result is None
        assert not dialog.distortion_coefficients.isEnabled()
        assert dialog.table.item(0, 7).text() == ""
        dialog.distortion_model.setCurrentIndex(dialog.distortion_model.findData("brown_conrady"))
        assert dialog.distortion_coefficients.isEnabled()

        dialog.distortion_coefficients.setText("not-json")
        dialog.project.click()
        assert "输入无效" in dialog.status.text()
        assert controller._projection_result is None
        dialog.close()
    finally:
        window.close()
        app.processEvents()
        context.throttle.stop()
        context.svc.stop()
        context.log_svc.close()

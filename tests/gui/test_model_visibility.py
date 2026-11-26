from pathlib import Path
from shutil import copy2
from time import monotonic, sleep

from PySide6.QtCore import QSettings, QTimer, Qt
from PySide6.QtGui import QContextMenuEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMenu

from interaction.gui import main_window
from interaction.gui.preview_window_session import create_workbench_window
from main import build_app_context


def _wait(app, predicate, timeout=15):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        sleep(.01)
    return False


def _click_menu_action(app, expected, failures):
    deadline = monotonic() + 3
    while monotonic() < deadline:
        app.processEvents()
        menu = QApplication.activePopupWidget()
        if isinstance(menu, QMenu) and menu.actions():
            try:
                action = next(action for action in menu.actions() if action.text() == expected)
                QTest.mouseClick(menu, Qt.MouseButton.LeftButton, pos=menu.actionGeometry(action).center())
            except BaseException as error:
                failures.append(error)
                menu.close()
            return
        sleep(.01)
    failures.append(AssertionError("context menu did not open"))


def test_live_model_visibility_context_menu_and_redraw(monkeypatch, tmp_path):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(main_window, "QSettings", lambda *_: QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat))
    context = build_app_context(max_workers=2)
    window = create_workbench_window(context, mode="normal")
    controller = window._controller
    try:
        source = Path(__file__).parents[1] / "fixtures" / "surface_projection" / "plane.stl"
        paths = []
        for dirname in ("first", "second"):
            folder = tmp_path / dirname
            folder.mkdir()
            path = folder / "same.stl"
            copy2(source, path)
            paths.append(path)
        for path in paths:
            controller.submit("import.workpiece", {"path": str(path)})
            assert _wait(app, lambda p=path: any(e.get("projection_target") and Path(e["projection_target"][4]) == p.resolve()
                                                  for e in controller.state.entities.values()))
        entities = [e for e in controller.state.entities.values() if e.get("source") == "live" and e.get("kind") == "mesh"]
        assert len(entities) == 2
        a, b = entities
        assert a["block"] != b["block"]
        memory_before = context.mm.dynamic_memory.get_block(a["block"])
        memory_identity = id(memory_before)
        memory_version = memory_before.version
        controller.select_live_model(a["block"])
        target_before = controller._projection_target()
        tree = controller._tree
        item_a = tree._items[a["entity_id"]]
        item_b = tree._items[b["entity_id"]]
        tree.tree.setCurrentItem(item_b)
        window.show()
        failures = []
        point = tree.tree.visualItemRect(item_a).center()
        QTest.mousePress(tree.tree.viewport(), Qt.MouseButton.RightButton, pos=point)
        assert controller.state.selected_id == b["entity_id"]
        QTest.mouseRelease(tree.tree.viewport(), Qt.MouseButton.RightButton, pos=point)
        QTimer.singleShot(0, lambda: _click_menu_action(app, "隐藏", failures))
        event = QContextMenuEvent(QContextMenuEvent.Reason.Mouse, point,
                                  tree.tree.viewport().mapToGlobal(point))
        QApplication.sendEvent(tree.tree.viewport(), event)
        assert not failures
        assert controller.state.selected_id == b["entity_id"]
        actor_a = window._viewport._models[a["block"]]["actor"]
        actor_b = window._viewport._models[b["block"]]["actor"]
        assert not actor_a.GetVisibility() and actor_b.GetVisibility()
        assert id(context.mm.dynamic_memory.get_block(a["block"])) == memory_identity
        assert context.mm.dynamic_memory.get_block(a["block"]).version == memory_version
        assert "已隐藏" in tree._items[a["entity_id"]].text(0)
        assert tree._items[a["entity_id"]].flags() & Qt.ItemFlag.ItemIsEnabled
        tree.set_entities(list(controller.state.entities.values()))
        item_a = tree._items[a["entity_id"]]
        tree.tree.setCurrentItem(item_a)
        point = tree.tree.visualItemRect(item_a).center()
        event = QContextMenuEvent(QContextMenuEvent.Reason.Mouse, point,
                                  tree.tree.viewport().mapToGlobal(point))
        tree.tree.setCurrentItem(tree._items[a["entity_id"]])
        assert controller.state.selected_id == a["entity_id"]
        assert controller._projection_target()[0] == target_before[0] and controller._projection_target()[4] == target_before[4]
        assert controller.projection_available("defect.project")
        assert window._viewport._pick_identity(actor_a) is None
        assert window._viewport._bbox_actor is None

        QTimer.singleShot(0, lambda: _click_menu_action(app, "显示", failures))
        QApplication.sendEvent(tree.tree.viewport(), event)
        assert actor_a.GetVisibility()
        QTimer.singleShot(0, lambda: _click_menu_action(app, "隐藏", failures))
        QApplication.sendEvent(tree.tree.viewport(), event)
        assert not failures and not actor_a.GetVisibility()

        controller.submit("model.transform", {"block": a["block"], "matrix": [1,0,0,1,0,1,0,0,0,0,1,0,0,0,0,1]})
        assert _wait(app, lambda: window._viewport._models.get(a["block"], {}).get("actor") is not None
                     and window._viewport._models[a["block"]]["actor"] is not actor_a)
        actor_a = window._viewport._models[a["block"]]["actor"]
        assert not actor_a.GetVisibility() and window._viewport._models[b["block"]]["actor"].GetVisibility()

        controller.submit("import.workpiece", {"path": str(paths[0])})
        assert _wait(app, lambda: window._viewport._models.get(a["block"], {}).get("actor") is not None
                     and window._viewport._models[a["block"]]["actor"] is not actor_a)
        actor_a = window._viewport._models[a["block"]]["actor"]
        assert not actor_a.GetVisibility()
        assert "已隐藏" in tree._items[a["entity_id"]].text(0)
        assert window._viewport._models[b["block"]]["actor"].GetVisibility()
        assert controller._projection_target()[0] == target_before[0]
        assert controller._projection_target()[4] == target_before[4]
    finally:
        window.close()
        app.processEvents()
        context.throttle.stop()
        context.svc.stop()
        context.log_svc.close()


def test_hidden_visibility_survives_failed_model_redraw_retry(monkeypatch, tmp_path):
    import trimesh

    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(main_window, "QSettings", lambda *_: QSettings(
        str(tmp_path / "retry-settings.ini"), QSettings.Format.IniFormat))
    context = build_app_context(max_workers=2)
    window = create_workbench_window(context, mode="normal")
    try:
        mesh = trimesh.creation.box()
        first = main_window.ModelUpdated(
            "retry-model", "retry.stl", 1, mesh,
            workpiece_frame_id="retry-frame", source_path="retry.stl",
        )
        window._on_display_gui(first)
        controller = window._controller
        controller.set_model_visible(first.block, False)
        assert not window._viewport._models[first.block]["actor"].GetVisibility()

        original_add_mesh = window._viewport.add_mesh

        def fail_draw(*_args, **_kwargs):
            raise RuntimeError("simulated transient draw failure")

        monkeypatch.setattr(window._viewport, "add_mesh", fail_draw)
        second = main_window.ModelUpdated(
            first.block, first.source, 2, mesh,
            workpiece_frame_id=first.workpiece_frame_id, source_path=first.source_path,
        )
        window._on_display_gui(second)
        entity = controller.state.entities[f"live:{first.block}"]
        assert entity["visible"] is False
        assert not window._viewport.has_model(first.block)
        assert "已隐藏" in controller._tree._items[entity["entity_id"]].text(0)

        monkeypatch.setattr(window._viewport, "add_mesh", original_add_mesh)
        window._retry_model_draws()
        actor = window._viewport._models[first.block]["actor"]
        assert not actor.GetVisibility()
        assert entity["visible"] is False
        assert "已隐藏" in controller._tree._items[entity["entity_id"]].text(0)
    finally:
        window.close()
        app.processEvents()
        context.throttle.stop()
        context.svc.stop()
        context.log_svc.close()

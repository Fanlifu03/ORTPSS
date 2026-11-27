"""GUI regressions for TASK-007 P4 import history and selection rebasing."""

import json
import os
from pathlib import Path
from threading import Event
from time import monotonic, sleep

import numpy as np
import pytest
import trimesh
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication, QMessageBox

from core.contracts.model_messages import ModelUpdated
from core.contracts.ui_messages import DEFECT_PROJECT_ACTION, RESOURCE_RELEASE_ACTION, CommandReply
from interaction.gui import main_window
from interaction.gui.defect_projection_dialog import SAMPLE_SCENE
from interaction.gui.preview_window_session import create_workbench_window
from interaction.gui.workbench_model_display import WorkbenchModelDisplay
from main import build_app_context


def _wait(app, predicate, timeout=20):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        sleep(.01)
    return False


def _window(monkeypatch, tmp_path):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(main_window, "QSettings", lambda *_: QSettings(
        str(tmp_path / "task007-settings.ini"), QSettings.Format.IniFormat))
    # These history tests also cover the legacy display protocol on an unshown window.
    monkeypatch.setattr(WorkbenchModelDisplay, "start", lambda _display: None)
    context = build_app_context(max_workers=2)
    window = create_workbench_window(context, mode="normal")
    return app, context, window, window._controller


def _write(path, extents):
    path.parent.mkdir(parents=True, exist_ok=True)
    trimesh.creation.box(extents=extents).export(path)


def _import(app, controller, path, *, status="succeeded"):
    request_id = controller.submit("import.workpiece", {"path": str(path)})
    assert _wait(app, lambda: request_id in controller._live_tasks
                 and controller._live_tasks[request_id].status in {"succeeded", "failed", "cancelled"}), (
        controller._live_tasks.get(request_id) or controller._pending.get(request_id)
    )
    event = controller._live_tasks[request_id]
    assert event.status == status, event
    return event


def _finish(app, context, window):
    window.close()
    app.processEvents()
    context.throttle.stop()
    context.svc.stop()
    context.log_svc.close()


@pytest.mark.parametrize("succeeds", [True, False])
def test_redo_import_while_hiding_unrelated_model_reconciles_both_outcomes(monkeypatch, tmp_path, succeeds):
    app, context, window, controller = _window(monkeypatch, tmp_path)
    paths = [tmp_path / name / f"{name}.stl" for name in ("A", "B")]
    try:
        # Import B first so A is the top global-history item and can be redone.
        for path, size in zip(reversed(paths), reversed(((1, 2, 3), (3, 2, 1)))):
            _write(path, size)
            _import(app, controller, path)
        entities = {Path(entity["projection_target"][4]).stem: entity
                    for entity in controller.state.entities.values() if entity.get("projection_target")}
        a, b = entities["A"], entities["B"]
        block = context.mm.dynamic_memory.get_block(a["block"])
        history = controller._undo_session.history

        # Undo A's import so the next redo is a model content replay.
        controller._undo_session.move("undo")
        assert _wait(app, lambda: history._move is None and a["entity_id"] not in controller.state.entities)

        entered, release = Event(), Event()
        play = context.svc._model_content.play

        def delayed(handle, direction, block_name, expected_version, frame_id, **kwargs):
            if handle.startswith("model:") and direction == "redo" and block_name == a["block"]:
                entered.set()
                assert release.wait(10)
                if not succeeds:
                    raise RuntimeError("injected import replay failure")
            return play(handle, direction, block_name, expected_version, frame_id, **kwargs)

        context.svc._model_content.play = delayed
        controller._undo_session.move("redo")
        assert entered.wait(5)
        controller.set_model_visible(b["block"], False)
        release.set()
        assert _wait(app, lambda: controller._undo_session.models.replay is None)
        context.svc._model_content.play = play

        assert not controller.state.entities[b["entity_id"]]["visible"]
        if succeeds:
            assert context.mm.dynamic_memory.get_block(a["block"]) is block
            assert controller.state.entities[a["entity_id"]]["workpiece_frame_id"] == a["workpiece_frame_id"]
            # The later hide is next to undo; A's import follows it.
            controller._undo_session.move("undo")
            assert _wait(app, lambda: controller.state.entities[b["entity_id"]]["visible"])
            controller._undo_session.move("undo")
            assert _wait(app, lambda: history._move is None and a["entity_id"] not in controller.state.entities)
            controller._undo_session.move("redo")
            assert _wait(app, lambda: history._move is None and a["entity_id"] in controller.state.entities)
            controller._undo_session.move("redo")
            assert _wait(app, lambda: not controller.state.entities[b["entity_id"]]["visible"])
        else:
            assert a["entity_id"] not in controller.state.entities
            controller._undo_session.move("undo")
            assert _wait(app, lambda: controller.state.entities[b["entity_id"]]["visible"])
            controller._undo_session.move("redo")
            assert _wait(app, lambda: not controller.state.entities[b["entity_id"]]["visible"])
    finally:
        _finish(app, context, window)


@pytest.mark.parametrize("succeeds", [True, False])
def test_undo_import_selection_rebases_to_c_or_a_when_b_is_clicked(monkeypatch, tmp_path, succeeds):
    app, context, window, controller = _window(monkeypatch, tmp_path)
    paths = [tmp_path / name / f"{name}.stl" for name in ("A", "B", "C")]
    try:
        for path, size in zip(paths[1:], ((2, 2, 2), (3, 3, 3))):
            _write(path, size)
            _import(app, controller, path)
        entities = {Path(entity["projection_target"][4]).stem: entity
                    for entity in controller.state.entities.values() if entity.get("projection_target")}
        b, c = (entities[name] for name in ("B", "C"))
        # Select C before importing A; the import automatically selects A.
        controller.select_live_model(c["block"])
        _write(paths[0], (4, 4, 4))
        _import(app, controller, paths[0])
        a = next(entity for entity in controller.state.entities.values()
                 if entity.get("projection_target") and Path(entity["projection_target"][4]) == paths[0].resolve())

        entered, release = Event(), Event()
        remove = context.svc._model_content.play

        def delayed(handle, direction, block_name, expected_version, frame_id, **kwargs):
            if handle.startswith("model:") and direction == "undo" and block_name == a["block"]:
                entered.set()
                assert release.wait(10)
                if not succeeds:
                    raise RuntimeError("injected import undo failure")
            return remove(handle, direction, block_name, expected_version, frame_id, **kwargs)

        context.svc._model_content.play = delayed
        controller._undo_session.move("undo")
        assert entered.wait(5)
        controller.select_user_model(b["name"], b["block"])
        release.set()
        assert _wait(app, lambda: controller._undo_session.models.replay is None)
        context.svc._model_content.play = remove
        assert controller.state.selected_id == b["entity_id"]

        expected = c if succeeds else a
        controller._undo_session.move("undo")
        assert _wait(app, lambda: controller.state.selected_id == expected["entity_id"])
        controller._undo_session.move("redo")
        assert _wait(app, lambda: controller.state.selected_id == b["entity_id"])
    finally:
        _finish(app, context, window)


def test_overwrite_space_prompt_defaults_to_cancel_and_retains_old_model(monkeypatch, tmp_path):
    app, context, window, controller = _window(monkeypatch, tmp_path)
    path = tmp_path / "A" / "A.stl"
    try:
        _write(path, (1, 2, 3))
        _import(app, controller, path)
        entity = next(e for e in controller.state.entities.values() if e.get("projection_target"))
        block = context.mm.dynamic_memory.get_block(entity["block"])
        old_mesh, old_frame, old_version = block.get("mesh"), block.get("workpiece_frame_id"), block.version
        old_digest = old_mesh.metadata["source_sha256"]
        old_vertices = np.asarray(old_mesh.vertices).copy()
        context.svc._model_content.max_bytes = 0
        prompts = []

        def cancel_default(parent, title, text, buttons, default):
            prompts.append((text, buttons, default))
            return default

        monkeypatch.setattr(QMessageBox, "question", cancel_default)
        _write(path, (4, 5, 6))
        _import(app, controller, path, status="failed")
        assert len(prompts) == 1 and prompts[0][2] == QMessageBox.StandardButton.Cancel
        assert all(part in prompts[0][0] for part in ("A.stl", "网格", "位姿", "恢复记录"))
        assert context.mm.dynamic_memory.get_block(entity["block"]) is block
        assert block.version == old_version
        assert block.get("mesh") is old_mesh
        assert block.get("mesh").metadata["source_sha256"] == old_digest
        assert block.get("workpiece_frame_id") == old_frame
        assert "已取消覆盖" in window.statusBar().currentMessage()

        controller.submit("model.transform", {
            "block": entity["block"],
            "matrix": [1, 0, 0, 1, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1],
        })
        assert _wait(app, lambda: block.version > old_version and
                     not np.array_equal(block.get("mesh").vertices, old_vertices))
    finally:
        _finish(app, context, window)


def test_overwrite_replays_exact_geometry_and_ignores_late_packet(tmp_path, monkeypatch):
    app, context, window, controller = _window(monkeypatch, tmp_path)
    history = controller._undo_session.history
    path = tmp_path / "one" / "part.stl"
    same_name = tmp_path / "two" / path.name
    try:
        _write(same_name, (8, 8, 8))
        other = _import(app, controller, same_name).diagnostics["block"]
        _write(path, (1, 2, 3))
        key = _import(app, controller, path).diagnostics["block"]
        manager = context.mm.dynamic_memory
        block = manager.get_block(key)
        old_mesh = block.get("mesh")
        old_frame = block.get("workpiece_frame_id")
        start_version = block.version
        assert key != other
        assert str(path.resolve()) in controller._tree._items[f"live:{key}"].toolTip(0)
        assert str(same_name.resolve()) in controller._tree._items[f"live:{other}"].toolTip(0)
        fixture = json.loads(SAMPLE_SCENE.read_text(encoding="utf-8"))
        fixture["mesh"].update(uri=str(path.resolve()), mesh_revision=start_version)
        fixture["image"]["uri"] = str(SAMPLE_SCENE.parent / fixture["image"]["uri"])
        manifest = tmp_path / "old-scene.json"
        manifest.write_text(json.dumps(fixture), encoding="utf-8")
        controller._open_projection(DEFECT_PROJECT_ACTION)
        draft = controller._projection_dialog
        assert draft.load_scene(manifest)

        def extent(block_name):
            actor = window._viewport._models[block_name]["actor"]
            bounds = actor.GetBounds()
            return np.subtract(bounds[1::2], bounds[::2])

        np.testing.assert_allclose(extent(key), (1, 2, 3))
        _write(path, (4, 5, 6))
        _import(app, controller, path)
        new_frame = block.get("workpiece_frame_id")
        new_mesh = block.get("mesh")
        assert manager.get_block(key) is block and block.version == start_version + 1
        assert old_frame != new_frame
        assert controller._projection_dialog is None
        assert old_mesh.metadata["source_sha256"] != new_mesh.metadata["source_sha256"]
        np.testing.assert_allclose(extent(key), (4, 5, 6))

        window._on_display_gui(ModelUpdated(key, path.name, start_version, old_mesh,
                                           workpiece_frame_id=old_frame, source_path=str(path.resolve())))
        np.testing.assert_allclose(extent(key), (4, 5, 6))
        controller._undo_session.move("undo")
        assert _wait(app, lambda: history._move is None and block.version == start_version + 2)
        assert "源 STL 已变化" in window.statusBar().currentMessage()
        assert block.get("mesh") is old_mesh and block.get("workpiece_frame_id") == old_frame
        assert controller._projection_dialog is draft and draft.has_scene and not draft.project.isEnabled()
        np.testing.assert_allclose(extent(key), (1, 2, 3))
        path.unlink()
        controller._undo_session.move("redo")
        assert _wait(app, lambda: history._move is None and block.version == start_version + 3)
        assert manager.get_block(key) is block and block.get("mesh") is new_mesh
        assert block.get("workpiece_frame_id") == new_frame
        np.testing.assert_allclose(extent(key), (4, 5, 6))
        np.testing.assert_allclose(extent(other), (8, 8, 8))
        assert "保留内容" in window.statusBar().currentMessage() and "源 STL 已缺失" in window.statusBar().currentMessage()
    finally:
        _finish(app, context, window)


def test_batch_compensates_only_confirmed_children_after_partial_failure(monkeypatch, tmp_path):
    app, context, window, controller = _window(monkeypatch, tmp_path)
    history = controller._undo_session.history
    paths = [tmp_path / f"{name}.stl" for name in ("A", "B")]
    try:
        for path in paths:
            _write(path, (1, 2, 3))
        controller.import_workpieces([str(path) for path in paths])
        assert _wait(app, lambda: len(controller.state.entities) == 2 and not history.pending)
        assert history.cursor == 1 and history.undo_label == "导入 2 个 STL"
        imported = [event for event in controller._live_tasks.values()
                    if event.diagnostics.get("action_id") == "import.workpiece"]
        assert len(imported) == 2 and all(event.status == "succeeded" for event in imported)
        assert {event.diagnostics["block"] for event in imported} == {
            row["block"] for row in controller.state.entities.values()
        }
        original_selection = controller.state.selected_id
        calls = []
        model_history = context.svc._model_content
        play = model_history.play

        def fail_second(handle, direction, block_name, expected_version, frame_id, **kwargs):
            calls.append((block_name, direction))
            if len(calls) == 2:
                raise RuntimeError("injected second child failure")
            return play(handle, direction, block_name, expected_version, frame_id, **kwargs)

        monkeypatch.setattr(model_history, "play", fail_second)
        controller._undo_session.move("undo")
        assert _wait(app, lambda: len(calls) == 3 and history._move is None)
        assert calls[0] == (calls[2][0], "undo") and calls[2][1] == "redo"
        assert calls[1][0] != calls[0][0] and calls[1][1] == "undo"
        assert history.cursor == 1 and not history.can_redo
        assert len(controller.state.entities) == 2 and controller.state.selected_id == original_selection
        assert all(context.mm.dynamic_memory.get_block(key) is not None for key, _direction in calls)
        assert "已补偿" in window.statusBar().currentMessage()
        events = [event for event in controller._live_tasks.values()
                  if event.diagnostics.get("action_id") == "model.pose.history.apply"]
        operations = [context.svc.task_status(event.task_id)["params"]["pose_operation"][:2] for event in events]
        assert len(operations) == 3 and len(set(operations)) == 3
    finally:
        _finish(app, context, window)


def test_release_receipt_recovery_leaves_unrelated_visibility_reversible(monkeypatch, tmp_path):
    app, context, window, controller = _window(monkeypatch, tmp_path)
    history = controller._undo_session.history
    try:
        keys = []
        for name in ("A", "B"):
            path = tmp_path / f"{name}.stl"
            _write(path, (1, 2, 3))
            keys.append(_import(app, controller, path).diagnostics["block"])
        a, b = keys
        model = context.mm.dynamic_memory.get_block(b)
        old_output = ModelUpdated(b, "B.stl", model.version, model.get("mesh"),
                                  workpiece_frame_id=model.get("workpiece_frame_id"))
        dropped = []

        def drop_release_reply(message):
            if isinstance(message, CommandReply) and message.action_id == RESOURCE_RELEASE_ACTION:
                dropped.append(message)
            else:
                window._forward_display(message)

        context.display.set_sink(drop_release_reply)
        controller.set_model_visible(a, False)
        controller.submit(RESOURCE_RELEASE_ACTION, {"block": b})
        assert _wait(app, lambda: dropped and f"live:{b}" not in controller.state.entities)
        assert model.closed and history.undo_label == "隐藏 A.stl"
        window._on_display_gui(old_output)
        assert f"live:{b}" not in controller.state.entities
        controller._undo_session.move("undo")
        assert controller.state.entities[f"live:{a}"]["visible"]
        controller._undo_session.move("redo")
        assert not controller.state.entities[f"live:{a}"]["visible"]
        assert context.mm.dynamic_memory.get_block(b) is None
    finally:
        _finish(app, context, window)


def test_rollback_at_new_session_leaves_active_model_and_legacy_import_usable(monkeypatch, tmp_path):
    app, context, window, controller = _window(monkeypatch, tmp_path)
    next_window = None
    try:
        keys = []
        for name in ("active", "retained"):
            path = tmp_path / f"{name}.stl"
            _write(path, (1, 2, 3))
            keys.append(_import(app, controller, path).diagnostics["block"])
        active, retained = [context.mm.dynamic_memory.get_block(key) for key in keys]
        controller.dispatch("resource.remove", "移除模型")
        history = controller._undo_session.history
        assert _wait(app, lambda: history.undo_label == "移除 retained.stl")
        assert context.mm.dynamic_memory.get_block(retained.name) is None and not retained.closed
        window.close()
        assert _wait(app, lambda: retained.closed and context.svc._model_content.diagnostics()["retained_items"] == 0)
        assert context.mm.dynamic_memory.get_block(active.name) is active and active.get("mesh") is not None

        monkeypatch.setenv("ORTPSS_MODEL_HISTORY", "0")
        next_window = create_workbench_window(context, mode="normal")
        path = tmp_path / "legacy.stl"
        _write(path, (2, 3, 4))
        _import(app, next_window._controller, path)
        assert not next_window._action_registry.actions["resource.remove"].isEnabled()
        assert next_window._controller._undo_session.history.reason("undo") == "导入撤销将在模型恢复阶段接入"
        assert context.mm.dynamic_memory.get_block(active.name) is active
    finally:
        _finish(app, context, next_window or window)


def test_replay_restores_retained_geometry_and_hash_when_source_bytes_change_without_stamp(monkeypatch, tmp_path):
    app, context, window, controller = _window(monkeypatch, tmp_path)
    path = tmp_path / "same-stamp.stl"
    try:
        _write(path, (1, 2, 3))
        block_id = _import(app, controller, path).diagnostics["block"]
        block = context.mm.dynamic_memory.get_block(block_id)
        retained_mesh = block.get("mesh")
        original_hash = retained_mesh.metadata["source_sha256"]
        first = path.stat()
        original_bytes = path.read_bytes()

        _write(path, (4, 5, 6))
        os.utime(path, ns=(first.st_atime_ns, first.st_mtime_ns))
        updated = path.stat()
        assert (updated.st_size, updated.st_mtime_ns) == (first.st_size, first.st_mtime_ns)
        assert path.read_bytes() != original_bytes

        assert _import(app, controller, path).diagnostics["block"] == block_id
        assert block.get("mesh").metadata["source_sha256"] != original_hash
        history = controller._undo_session.history
        version = block.version
        controller._undo_session.move("undo")
        assert _wait(app, lambda: history._move is None and block.version == version + 1)
        assert block.get("mesh") is retained_mesh
        assert block.get("mesh").metadata["source_sha256"] == original_hash
        np.testing.assert_allclose(block.get("mesh").extents, (1, 2, 3))
        status = window.statusBar().currentMessage()
        assert "保留内容" in status
        assert "源 STL 已变化" not in status
    finally:
        _finish(app, context, window)

"""Drive the real preview menu through the window and file-loading workflow."""

import json
import sys

import pytest

from interaction.gui import main_window, preview_directory
from interaction.gui.preview_window_session import PreviewWindowSession, create_workbench_window
from main import build_app_context, build_preview_context
from service.preview_scene_reader import DEFAULT_PREVIEW_DATA_DIR, PREVIEW_SCENE_FILENAME, PreviewSceneReader


def test_preview_menu_loads_fixed_file_and_reloads_after_directory_change(tmp_path, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setitem(sys.modules, "pyvistaqt", None)
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication, QMenu

    def settings(_organization, name):
        return QSettings(str(tmp_path / f"{name}.ini"), QSettings.Format.IniFormat)

    monkeypatch.setattr(main_window, "QSettings", settings)
    monkeypatch.setattr(preview_directory, "QSettings", settings)
    app = QApplication.instance() or QApplication([])
    source = PreviewSceneReader(DEFAULT_PREVIEW_DATA_DIR).read()
    initial_dir = tmp_path / "初始 数据"
    chosen_dir = tmp_path / "修改 后"
    missing_dir = tmp_path / "缺少场景"
    for directory in (initial_dir, chosen_dir, missing_dir):
        directory.mkdir()

    def write_scene(directory, name):
        source["entities"][0]["name"] = name
        (directory / PREVIEW_SCENE_FILENAME).write_text(json.dumps(source, ensure_ascii=False), encoding="utf-8")

    write_scene(initial_dir, "来自初始目录")
    write_scene(chosen_dir, "来自改选目录")
    directory = preview_directory.PreviewDirectory(initial_dir)
    contexts = []

    def build_preview():
        context = build_preview_context(lambda: directory.path)
        contexts.append(context)
        return context

    preview = PreviewWindowSession(build_preview, directory)
    normal = build_app_context(max_workers=2)
    window = create_workbench_window(normal, mode="normal")
    window.preview_requested.connect(preview.open)
    window.workbench_closed.connect(preview.close)
    window.show()
    try:
        assert window.findChild(QMenu, "menuPreview").menuAction().isVisible()
        open_action = window._action_registry.actions["preview.open"]
        assert open_action.isVisible()
        assert contexts == []
        open_action.trigger()
        assert len(contexts) == 1
        preview_window = next(widget for widget in app.topLevelWidgets()
                              if isinstance(widget, main_window.MainWindow) and widget._mode == "preview")
        actions = preview_window._action_registry.actions
        assert not actions["preview.open"].isVisible()
        assert actions["preview.data_directory"].isVisible()
        state = preview_window._controller.state
        assert state.entities["workpiece.sample"]["name"] == "来自初始目录"
        assert set(state.layers) == {"layer.base", "layer.coat", "layer.path"}
        assert window._controller.state.entities == {}

        selections = iter((str(chosen_dir), "", str(missing_dir), str(chosen_dir)))

        def choose_directory(*_args):
            return next(selections)

        monkeypatch.setattr(preview_directory.QFileDialog, "getExistingDirectory", choose_directory)
        actions["preview.data_directory"].trigger()
        assert state.entities["workpiece.sample"]["name"] == "来自改选目录"
        assert preview_directory.PreviewDirectory(initial_dir).path == chosen_dir
        generation = state.generation
        actions["preview.data_directory"].trigger()
        assert state.generation == generation

        actions["preview.data_directory"].trigger()
        assert PREVIEW_SCENE_FILENAME in preview_window.statusBar().currentMessage()
        assert state.entities["workpiece.sample"]["name"] == "来自改选目录"
        actions["preview.data_directory"].trigger()
        write_scene(chosen_dir, "同窗口重新读取")
        open_action.trigger()
        assert len(contexts) == 1
        assert state.entities["workpiece.sample"]["name"] == "同窗口重新读取"

        actions["preview.close"].trigger()
        assert contexts[0].log_svc.closed
        assert window.isVisible() and normal.svc.scheduled
        open_action.trigger()
        assert len(contexts) == 2
        window.close()
        assert contexts[1].log_svc.closed
    finally:
        preview.close()
        window.close()
        app.processEvents()
        normal.throttle.stop()
        normal.svc.stop()
        normal.log_svc.close()


@pytest.mark.parametrize("content", ["{ broken JSON", '{"scene_id":"sample","entities":[]}'])
def test_malformed_preview_file_reports_its_path(tmp_path, content):
    path = tmp_path / PREVIEW_SCENE_FILENAME
    path.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError) as error:
        PreviewSceneReader(tmp_path).read()
    assert str(path) in str(error.value)


@pytest.mark.parametrize(("section", "field", "value"), [
    ("entities", "name", []),
    ("entities", "geometry", {"coordinates": 12}),
    ("entities", "geometry", {"holes": None}),
    ("layers", "opacity", float("nan")),
    ("tasks", "progress", "half"),
])
def test_invalid_scene_rows_fail_before_display(tmp_path, section, field, value):
    scene = PreviewSceneReader(DEFAULT_PREVIEW_DATA_DIR).read()
    scene[section][0][field] = value
    (tmp_path / PREVIEW_SCENE_FILENAME).write_text(json.dumps(scene), encoding="utf-8")
    with pytest.raises(ValueError, match=field):
        PreviewSceneReader(tmp_path).read()

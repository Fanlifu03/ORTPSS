"""The task dock clears terminal rows without disturbing live work."""

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication, QToolButton

from core.contracts.ui_messages import TaskEvent
from interaction.gui import main_window


def test_clear_finished_tasks_preserves_active_rows_and_other_panels(monkeypatch, tmp_path):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(main_window, "QSettings", lambda *_: QSettings(
        str(tmp_path / "task-panel.ini"), QSettings.Format.IniFormat,
    ))
    window = main_window.MainWindow()
    controller = window._controller
    panel = controller._tasks
    clear = panel.findChild(QToolButton, "clearFinishedTasksButton")

    def publish(task_id, status, sequence):
        controller.handle_result(TaskEvent(
            task_id, task_id, controller.state.project_id, controller.state.generation, None, sequence, status,
            diagnostics={"action_id": "compute", "message": "", "block": task_id},
        ))

    def visible_tasks():
        return {panel.table.item(row, 0).text(): panel.table.item(row, 2).text()
                for row in range(panel.table.rowCount())}

    try:
        assert clear.text() == "清空已完成任务" and not clear.isHidden() and not clear.isEnabled()
        for sequence, status in enumerate(("succeeded", "failed", "cancelled", "running", "queued", "cancelling")):
            publish(status, status, sequence)
        assert panel.table.rowCount() == 6 and clear.isEnabled()
        panel.table.selectRow(3)

        controller._path_points.set_points([{
            "point_id": "P1", "index": 1, "block_id": "model", "xyz": (0, 0, 0),
            "frame": "model", "unit": "mm", "segment_type": "line",
        }])
        controller._layers.set_defect_annotations("1/1", "0/0", [
            {"id": "D1", "kind": "point", "status": "hit"},
        ])
        defect = controller._layers.defects.topLevelItem(0).child(0)
        window._log_panel._on_append_text("保留原日志")

        clear.click()
        assert visible_tasks() == {"running": "运行", "queued": "排队", "cancelling": "取消中"}
        assert panel.selected_task()["task_id"] == "running"
        assert not clear.isEnabled()
        assert set(controller._active_block_tasks) == {"running", "queued", "cancelling"}
        assert controller._path_points.table.item(0, 0).text() == "P1"
        assert controller._layers.defects.topLevelItem(0).child(0) is defect
        assert "保留原日志" in window._log_panel._view.toPlainText()

        publish("succeeded", "running", 6)
        publish("failed", "failed", 7)
        publish("cancelling", "cancelled", 8)
        assert visible_tasks() == {"running": "运行", "queued": "排队", "cancelling": "已取消"}
        assert set(controller._active_block_tasks) == {"running", "queued"}
        panel.table.selectRow(2)
        assert panel.selected_task()["status"] == "cancelled"
        clear.click()
        assert visible_tasks() == {"running": "运行", "queued": "排队"}
        assert panel.selected_task() is None and not clear.isEnabled()

        publish("queued", "succeeded", 9)
        publish("running", "failed", 10)
        assert clear.isEnabled()
        clear.click()
        assert not visible_tasks() and not panel._empty.isHidden()
    finally:
        window.close()
        app.processEvents()

from PySide6.QtWidgets import QApplication

from interaction.gui.panels.workbench_panels import TaskPanel


def test_live_stl_import_progress_text_updates_without_cell_widget():
    app = QApplication.instance() or QApplication([])
    panel = TaskPanel()
    task = {
        "task_id": "task-1", "action_id": "import.workpiece", "status": "running",
        "progress": 0.0, "source": "live", "message": "", "block": None,
    }
    panel.set_tasks([task])
    assert panel.table.item(0, 3).text() == "0%"
    assert panel.table.cellWidget(0, 3) is None
    for progress in (0.13, 0.42):
        task["progress"] = progress
        panel.set_tasks([task])
        assert panel.table.item(0, 3).text() == f"{int(progress * 100)}%"
        assert panel.table.cellWidget(0, 3) is None
    panel.table.selectRow(0)
    task["status"] = "cancelled"
    panel.set_tasks([task])
    assert panel.table.item(0, 3).text() == "42%"
    compute = {**task, "task_id": "task-2", "action_id": "model.compute", "source": "live"}
    panel.set_tasks([compute])
    assert panel.table.item(0, 3).text() == "42%"
    task["status"] = "succeeded"
    panel.set_tasks([task])
    assert panel.table.item(0, 3).text() == "100%"
    assert panel.table.cellWidget(0, 3) is None
    panel.close()
    app.processEvents()


def test_worker_task_events_are_queued_and_stale_events_are_ignored(monkeypatch, tmp_path):
    import threading

    from PySide6.QtCore import QSettings
    from core.contracts.ui_messages import TaskEvent
    from interaction.gui import main_window
    from interaction.gui.preview_window_session import create_workbench_window
    from main import build_app_context

    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(
        main_window, "QSettings", lambda *_: QSettings(str(tmp_path / "window.ini"), QSettings.IniFormat),
    )
    ctx = build_app_context(max_workers=2)
    window = create_workbench_window(ctx, mode="normal")
    try:
        state = window._controller.state
        table = window._controller._tasks.table

        def event(sequence, progress, generation=None):
            return TaskEvent(
                "req", "task", state.project_id, state.generation if generation is None else generation,
                None, sequence, "running", progress,
                {"action_id": "import.workpiece", "message": "", "cancellable": True},
            )

        expected = event(1, 0.25)
        worker = threading.Thread(target=ctx.biz.on_result, args=(expected,))
        worker.start()
        worker.join()
        assert table.item(0, 3) is None
        assert table.cellWidget(0, 3) is None
        app.processEvents()
        assert table.item(0, 3).text() == "25%"
        assert table.cellWidget(0, 3) is None

        for stale in (event(0, 0.8), event(2, 0.8, generation=state.generation + 1)):
            worker = threading.Thread(target=ctx.biz.on_result, args=(stale,))
            worker.start()
            worker.join()
            app.processEvents()
            assert table.item(0, 3).text() == "25%"
            assert table.cellWidget(0, 3) is None
    finally:
        window.close()
        app.processEvents()
        ctx.throttle.stop()
        ctx.svc.stop()
        ctx.log_svc.close()

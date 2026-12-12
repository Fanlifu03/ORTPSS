"""Verify the capability boundary using the same assembly as the application."""

from unittest.mock import Mock

import pytest

from core.contracts.ui_messages import CAPABILITIES_ACTION, CommandReply, POSE_WORKBENCH_ACTIONS
from core.contracts.model_messages import MODEL_DISPLAY_CONTROL
from interaction.gui.actions import ACTION_SPECS
from interaction.gui.command_gateway import CommandGateway
from main import build_app_context, build_preview_context


TRAJECTORY_ACTIONS = (
    "path.point.insert", "path.point.update", "path.point.delete",
    "path.event.insert", "path.event.update", "path.event.delete",
    "path.offset", "path.extend", "path.block.delete",
)
CONNECTED_ACTIONS = {
    "import.workpiece", "model.transform", "model.pose.undo", "model.pose.redo",
    "resource.release", "task.cancel", "import.defects", "defect.project",
}
UNAVAILABLE_ACTIONS = (
    "project.new", "project.open", "project.save", "project.save_as",
    "import.thickness", "import.respray_image",
    "region.evaluate_micropore", "region.evaluate_thickness", "region.evaluate_defect",
    "region.evaluate_respray", "region.accept", "region.ignore", "region.partition",
    "plan.micropore", "plan.over_thickness", "plan.surface_defect", "plan.respray",
    *TRAJECTORY_ACTIONS,
    "library.quality", "library.process", "export.settings", "export.preview",
    "export.execute", "account.login", "account.session",
)


@pytest.mark.parametrize("mode", ["normal", "preview"])
def test_workbench_capability_inventory_and_unavailable_commands(mode, monkeypatch):
    context = build_app_context(max_workers=2) if mode == "normal" else build_preview_context()
    replies = []
    context.display.set_sink(replies.append)
    gateway = CommandGateway(context.interactor)
    send_to_service = Mock()
    if context.svc is not None:
        monkeypatch.setattr(context.svc, "receive_signal", send_to_service)
    try:
        registered = {spec.action_id for spec in ACTION_SPECS if spec.route == "business"}
        assert registered | {"model.transform"} == CONNECTED_ACTIONS | set(UNAVAILABLE_ACTIONS)
        query = gateway.create(CAPABILITIES_ACTION, mode=mode)
        assert gateway.send(query)
        assert len(replies) == 1
        inventory = replies.pop()
        assert inventory.request_id == query.request_id
        assert inventory.status == "succeeded"
        rows = inventory.payload["capabilities"]
        capabilities = {row["action_id"]: row["available"] for row in rows}
        controls = {MODEL_DISPLAY_CONTROL, *POSE_WORKBENCH_ACTIONS}
        expected_connected = CONNECTED_ACTIONS | controls if mode == "normal" else set()
        expected_inventory = registered | {"model.transform"} | controls
        assert len(rows) == len(capabilities)
        assert capabilities == {
            action_id: action_id in expected_connected for action_id in expected_inventory
        }

        for action_id in sorted(set(capabilities) - expected_connected):
            command = gateway.create(
                action_id, mode=mode, project_id="project.sample", entity_ids=("block.1",),
                ui_generation=4, input_version=1, payload={"point_id": "p.001"},
            )
            assert not gateway.send(command), action_id
            assert len(replies) == 1, action_id
            reply = replies.pop()
            assert isinstance(reply, CommandReply)
            assert (reply.request_id, reply.action_id, reply.project_id, reply.ui_generation) == (
                command.request_id, action_id, "project.sample", 4,
            )
            assert (reply.status, reply.reason_code, reply.source) == (
                "not_connected", "not_connected", "live" if mode == "normal" else "sample",
            ), action_id
            assert reply.payload == {}

        send_to_service.assert_not_called()
        if context.svc is not None:
            assert context.file_writer.write_count == 0
    finally:
        context.display.set_sink(None)
        if context.svc is not None:
            context.throttle.stop()
            context.svc.stop()
        context.log_svc.close()


def test_sample_trajectory_table_is_read_only_and_resets(monkeypatch):
    from PySide6.QtWidgets import QAbstractItemView, QApplication, QLabel, QMainWindow

    from interaction.gui.panels.workbench_panels import WorkbenchPanels
    from interaction.gui.workbench_controller import WorkbenchController

    app = QApplication.instance() or QApplication([])
    window = QMainWindow()
    panels = WorkbenchPanels(window)
    context = build_preview_context()
    controller = WorkbenchController(
        window, context.interactor, Mock(plotter=None), mode="preview", tree=panels.project_tree,
        properties=panels.properties, layers=panels.layers, path_points=panels.path_points,
        tasks=panels.tasks, selection_label=QLabel(window), on_live_select=None,
    )
    context.display.set_sink(controller.handle_result)
    table = panels.path_points.table
    try:
        controller.start()
        assert table.editTriggers() == QAbstractItemView.EditTrigger.NoEditTriggers
        expected = [("p.001", "block.1"), ("p.002", "block.1"), ("p.003", "block.2"), ("p.004", "block.2")]

        def displayed_points():
            return [(table.item(row, 0).text(), table.item(row, 2).text()) for row in range(table.rowCount())]

        assert displayed_points() == expected

        controller.load_preview("empty")
        assert table.rowCount() == 0
        controller.load_preview("sample")
        assert displayed_points() == expected
    finally:
        context.display.set_sink(None)
        context.log_svc.close()
        window.close()
        app.processEvents()

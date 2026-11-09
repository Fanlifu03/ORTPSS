"""Coordinate workbench intents and typed results on the GUI thread."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QObject
from PySide6.QtWidgets import QMessageBox

from core.contracts.ui_messages import (
    CAPABILITIES_ACTION,
    PREVIEW_SCENE_ACTION,
    Capability,
    CommandReply,
    TaskEvent,
    UiCommand,
)

from .command_gateway import CommandGateway
from .ui_state import WorkbenchState
from .viewport_adapter import ViewportAdapter


class WorkbenchController(QObject):
    def __init__(
        self, window, interactor, viewport, *, mode, tree, properties, layers,
        path_points, tasks, selection_label, on_live_select,
    ) -> None:
        super().__init__(window)
        self.state = WorkbenchState(mode=mode)
        self._gateway = CommandGateway(interactor) if interactor is not None else None
        self._window = window
        self._tree = tree
        self._properties = properties
        self._layers = layers
        self._path_points = path_points
        self._tasks = tasks
        self._selection_label = selection_label
        self._on_live_select = on_live_select
        self._capabilities: dict[str, Capability] = {}
        self._pending: dict[str, UiCommand] = {}
        self._viewport = ViewportAdapter(
            viewport,
            on_pick=self.select if mode == "preview" else None,
            on_clear_selection=(lambda: self.select(None)) if mode == "preview" else None,
        )
        tree.entity_selected.connect(
            self._on_tree_selection
        )
        layers.layer_visibility_changed.connect(self.set_layer_visible)
        layers.layer_opacity_changed.connect(self.set_layer_opacity)

    def start(self) -> None:
        self.submit(CAPABILITIES_ACTION)
        if self.state.mode == "preview":
            self.load_preview("sample")

    def load_preview(self, scene_id: str) -> None:
        if self.state.mode != "preview":
            return
        self.state.generation += 1
        self._pending.clear()
        self.submit(PREVIEW_SCENE_ACTION, {"scene_id": scene_id})

    def submit(self, action_id: str, payload: dict | None = None) -> str | None:
        if self._gateway is None:
            self._status("请求通路不可用")
            return None
        state = self.state
        command = self._gateway.create(
            action_id,
            project_id=state.project_id,
            entity_ids=(state.selected_id,) if state.selected_id else (),
            ui_generation=state.generation,
            payload=payload,
            mode=state.mode,
        )
        self._pending[command.request_id] = command
        if not self._gateway.send(command) and self._pending.pop(command.request_id, None):
            self._status("未收到请求回复")
        return command.request_id

    def handle_result(self, result: Any) -> bool:
        if isinstance(result, TaskEvent):
            # GUI-07 owns event history and the task lifecycle.
            return True
        if not isinstance(result, CommandReply):
            return False
        command = self._pending.get(result.request_id)
        expected_source = "sample" if self.state.mode == "preview" else "live"
        if (
            command is None
            or result.action_id != command.action_id
            or result.ui_generation != self.state.generation
            or result.project_id != command.project_id
            or result.source != expected_source
        ):
            return True
        if result.status != "accepted":
            self._pending.pop(result.request_id)
        if result.status == "succeeded" and result.action_id == CAPABILITIES_ACTION:
            self._capabilities = {
                entry["action_id"]: Capability(**entry)
                for entry in result.payload["capabilities"]
            }
        elif result.status == "succeeded" and result.action_id == PREVIEW_SCENE_ACTION:
            self._show_scene(result.payload)
        else:
            self._status(result.message or f"请求状态 {result.status}")
        return True

    def _show_scene(self, scene: dict) -> None:
        self.state.project_id = scene["project_id"]
        self.state.entities = {entity["entity_id"]: entity for entity in scene["entities"]}
        self.state.layers = {layer["layer_id"]: layer for layer in scene["layers"]}
        self._tree.set_entities(scene["entities"])
        self._properties.set_entity(None)
        self._layers.set_layers(scene["layers"])
        self._path_points.set_points(scene["points"])
        self._tasks.set_tasks(scene["tasks"])
        loaded = self._viewport.load_scene(scene["entities"])
        self.select(None)
        for layer in scene["layers"]:
            self.set_layer_visible(layer["layer_id"], layer["visible"])
            self.set_layer_opacity(layer["layer_id"], layer["opacity"])
        self._status("已载入样例场景" if loaded else "预览数据已载入，3D 视口不可用")
        if scene["scene_id"] == "empty":
            self._status("空场景，可从预览菜单重新载入样例")

    def select(self, entity_id: str | None) -> None:
        entity = self.state.entities.get(entity_id)
        self.state.selected_id = entity_id if entity else None
        self._tree.set_selected(self.state.selected_id)
        self._properties.set_entity(entity)
        if self.state.mode == "preview":
            self._viewport.set_selected(self.state.selected_id)
        self._selection_label.setText(f"对象 · {entity['name']}" if entity else "未选择对象")

    def record_live_model(self, source: str, block: str) -> None:
        entity_id = f"live:{block}"
        if entity_id not in self.state.entities:
            self.state.entities[entity_id] = {
                "entity_id": entity_id, "kind": "mesh", "name": source,
                "source": "live", "block": block,
            }
            self._tree.set_entities(list(self.state.entities.values()))

    def select_live_model(self, block: str | None) -> None:
        self.select(f"live:{block}" if block else None)

    def _on_tree_selection(self, entity: dict | None) -> None:
        if self.state.mode == "normal":
            if entity is not None:
                self._on_live_select(entity["name"], entity["block"])
            return
        self.select(entity["entity_id"] if entity else None)

    def set_layer_visible(self, layer_id: str, visible: bool) -> None:
        if layer_id in self.state.layers:
            self.state.layers[layer_id]["visible"] = visible
            self._viewport.set_layer_visible(layer_id, visible)
            selected = self.state.entities.get(self.state.selected_id)
            if selected and selected.get("layer_id") == layer_id:
                self._viewport.set_selected(self.state.selected_id if visible else None)

    def set_layer_opacity(self, layer_id: str, opacity: float) -> None:
        if layer_id in self.state.layers:
            self.state.layers[layer_id]["opacity"] = opacity
            self._viewport.set_layer_opacity(layer_id, opacity)

    def dispatch(self, action_id: str, text: str) -> None:
        if action_id == "preview.sample":
            self.load_preview("sample")
        elif action_id == "preview.empty" or (
            action_id == "project.close" and self.state.mode == "preview"
        ):
            self.load_preview("empty")
        elif action_id == "project.close":
            self._status("当前没有已打开的工程")
        elif action_id == "view.fit":
            self._viewport.fit()
        elif action_id == "view.reset_camera":
            self._viewport.reset_camera()
        elif action_id == "view.locate_selection":
            entity = self.state.entities.get(self.state.selected_id)
            if entity is None:
                self._status("请在项目树选择一个可视对象")
            elif self.state.mode == "normal":
                self._viewport.focus(entity["name"])
            elif not self._viewport.focus(entity["entity_id"]):
                self._status("选中对象当前不可见")
        elif action_id == "help.about":
            QMessageBox.about(self._window, "关于 ORTPSS", "ORTPSS 涂装修复工作台")
        elif action_id == "help.workflow":
            QMessageBox.information(
                self._window, "工作流程",
                "导入工件和检测数据 → 判定修复区域 → 规划与编辑路径 → 检查及导出。",
            )
        elif action_id == "task.details":
            task = self._tasks.selected_task()
            if task is None:
                self._status("请在任务面板选择一条记录")
                return
            QMessageBox.information(
                self._window, "任务详情",
                f"{task['task_id']}\n{task['action_id']}\n{task['message']}",
            )
        elif action_id in {"edit.undo", "edit.redo", "edit.discard_draft"}:
            self._status("当前没有可操作的界面草稿")
        else:
            self._show_entry_status(action_id, text)

    def _show_entry_status(self, action_id: str, text: str) -> None:
        capability = self._capabilities.get(action_id)
        reason = (
            capability.message if capability is not None and not capability.available
            else "交互将在后续 GUI 工单中提供。"
        )
        dialog = QMessageBox(self._window)
        dialog.setWindowTitle(text)
        dialog.setText(reason)
        dialog.setInformativeText("当前入口用于查看接入状态，详细界面将在后续 GUI 工单中提供。")
        if capability is not None:
            dialog.addButton("执行", QMessageBox.ButtonRole.ActionRole).setEnabled(False)
        dialog.addButton(QMessageBox.StandardButton.Close)
        dialog.exec()

    def _status(self, message: str) -> None:
        self._window.statusBar().showMessage(message, 5000)

"""Coordinate workbench intents and typed results on the GUI thread."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QMessageBox

from core.contracts.model_messages import SurfaceProjectionUpdated
from core.contracts.ui_messages import (
    CAPABILITIES_ACTION,
    DEFECT_IMPORT_ACTION,
    DEFECT_PROJECT_ACTION,
    POSE_HISTORY_ACTIONS,
    POSE_UNDO_ACTION,
    PREVIEW_SCENE_ACTION,
    RESOURCE_RELEASE_ACTION,
    TASK_CANCEL_ACTION,
    Capability,
    CommandReply,
    ResourceSnapshot,
    TaskEvent,
    UiCommand,
)

from .command_gateway import CommandGateway
from .ui_state import WorkbenchState
from .viewport_adapter import ViewportAdapter


class WorkbenchController(QObject):
    availability_changed = Signal()

    def __init__(
        self, window, interactor, viewport, *, mode, tree, properties, layers,
        path_points, tasks, selection_label, on_live_select, resources=None, on_release=None,
        pose_context_available=None,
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
        self._resources = resources
        self._on_release = on_release
        self._pose_context_available = pose_context_available
        self._pose_history: dict[str, tuple[int, bool, bool]] = {}
        self._resource_revision = 0
        self._live_tasks: dict[str, TaskEvent] = {}
        self._active_block_tasks: dict[str, set[str]] = {}
        self._resource_busy: dict[str, bool] = {}
        self._capabilities: dict[str, Capability] = {}
        self._pending: dict[str, UiCommand] = {}
        self._layers.set_empty_message("当前未选择工件，也未载入缺陷场景。")
        self._viewport = ViewportAdapter(
            viewport,
            on_pick=self.select if mode == "preview" else None,
            on_clear_selection=(lambda: self.select(None)) if mode == "preview" else None,
        )
        from ..workflows.projection_session import ProjectionSessionCoordinator
        self._projection_session = ProjectionSessionCoordinator(
            self, window=window, state=self.state, layers=layers, viewport=self._viewport,
            submit=self.submit, status=self._status, capability=self.projection_available,
            drop_pending=lambda request: self._pending.pop(request, None),
        )
        tree.entity_selected.connect(
            self._on_tree_selection
        )
        layers.layer_visibility_changed.connect(self.set_layer_visible)
        layers.layer_opacity_changed.connect(self.set_layer_opacity)
        layers.defect_opacity_changed.connect(self.set_defect_opacity)
        layers.defect_annotation_activated.connect(self._edit_projection_annotation)
        tasks.selection_changed.connect(self.availability_changed)
        if resources is not None:
            resources.selection_changed.connect(self.availability_changed)

    @property
    def _projection_dialog(self):
        return getattr(self, "_projection_session", None).dialog if hasattr(self, "_projection_session") else None

    @property
    def _layer_state(self):
        return (self._projection_session.layer_state if hasattr(self, "_projection_session")
                else "当前未选择工件，也未载入缺陷场景。")

    @property
    def _projection_result(self):
        return self._projection_session.result if hasattr(self, "_projection_session") else None

    @property
    def _projection_request(self):
        return self._projection_session.request if hasattr(self, "_projection_session") else None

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
        if action_id == DEFECT_PROJECT_ACTION:
            self._projection_session.begin(command)
        self.availability_changed.emit()
        if not self._gateway.send(command) and self._pending.pop(command.request_id, None):
            self._status("未收到请求回复")
            if action_id == DEFECT_PROJECT_ACTION:
                self._projection_session._invalidate_projection("未收到贴面任务回复。", cancel=False)
            self.availability_changed.emit()
        return command.request_id

    def handle_result(self, result: Any) -> bool:
        if isinstance(result, SurfaceProjectionUpdated):
            self._projection_session._show_projection(result)
            return True
        if isinstance(result, TaskEvent):
            self._update_task(result)
            return True
        if isinstance(result, ResourceSnapshot):
            if (
                self.state.mode == "normal" and self._resources is not None
                and result.revision >= self._resource_revision
            ):
                previous_blocks = set(self._resources._rows)
                next_blocks = {row["block"] for row in result.rows}
                self._resource_revision = result.revision
                self._resource_busy = {row["block"]: bool(row.get("busy")) for row in result.rows}
                self._resources.update_snapshot(result.rows)
                missing = previous_blocks - next_blocks
                selected = self.state.entities.get(self.state.selected_id)
                if selected and selected.get("block") in missing:
                    self._on_live_select(None, None)
                for block in missing:
                    self.remove_live_model(block)
                    if self._on_release is not None:
                        self._on_release(block)
                for row in result.rows:
                    entity = self.state.entities.get(f"live:{row['block']}")
                    if entity and entity.get("projection_target"):
                        target = entity["projection_target"]
                        if row["version"] > target[2]:
                            entity.pop("projection_target")
                            self._projection_session._sync_projection_target()
                    if "can_undo" in row:
                        self._pose_history[row["block"]] = (
                            row["version"], row["can_undo"], row["can_redo"],
                        )
                self.availability_changed.emit()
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
        if (result.status != "accepted" or result.action_id in (TASK_CANCEL_ACTION, *POSE_HISTORY_ACTIONS)
                or result.action_id in {"import.workpiece", "model.transform", DEFECT_PROJECT_ACTION}):
            self._pending.pop(result.request_id)
        if result.status == "succeeded" and result.action_id == CAPABILITIES_ACTION:
            self._capabilities = {
                entry["action_id"]: Capability(**entry)
                for entry in result.payload["capabilities"]
            }
        elif result.action_id == PREVIEW_SCENE_ACTION:
            if result.status == "succeeded":
                self._show_scene(result.payload)
            else:
                self._window.statusBar().showMessage(result.message or f"请求状态 {result.status}")
        elif result.action_id == RESOURCE_RELEASE_ACTION and result.status == "succeeded":
            self._resource_revision = max(self._resource_revision, result.payload["revision"])
            block = result.payload["block"]
            self.remove_live_model(block)
            self._on_release(block)
            self._resources.remove_block(block)
            self._resources.request_snapshot()
            self._status(result.message)
        elif result.action_id == DEFECT_PROJECT_ACTION:
            if result.status != "accepted" and result.request_id == self._projection_request:
                self._projection_session._invalidate_projection(result.message, cancel=False)
        elif result.action_id in (*POSE_HISTORY_ACTIONS, "model.transform", "import.workpiece") and result.status == "accepted":
            # The correlated TaskEvent owns the progress and final message.
            pass
        else:
            self._status(result.message or f"请求状态 {result.status}")
        self.availability_changed.emit()
        return True

    def _update_task(self, event: TaskEvent) -> None:
        if (
            self.state.mode != "normal" or event.ui_generation != self.state.generation
            or event.project_id != self.state.project_id
        ):
            return
        previous = self._live_tasks.get(event.task_id)
        if previous and (
            event.sequence <= previous.sequence
            or previous.status in {"succeeded", "failed", "cancelled"}
        ):
            return
        self._live_tasks[event.task_id] = event
        self._projection_session.on_task(event)
        block = event.diagnostics.get("block")
        if block:
            active = self._active_block_tasks.setdefault(block, set())
            if event.status in {"queued", "running", "cancelling"}:
                active.add(event.task_id)
            else:
                active.discard(event.task_id)
                if not active:
                    self._active_block_tasks.pop(block, None)
        if block and "can_undo" in event.diagnostics:
            sequence, _, _ = self._pose_history.get(block, (-1, False, False))
            if event.diagnostics.get("version", 0) >= sequence:
                self._pose_history[block] = (
                    event.diagnostics.get("version", 0), event.diagnostics["can_undo"], event.diagnostics["can_redo"],
                )
        if event.diagnostics.get("action_id") in (*POSE_HISTORY_ACTIONS, "model.transform", "import.workpiece"):
            if event.status == "succeeded":
                self._status({POSE_UNDO_ACTION: "已撤销模型位姿", "model.pose.redo": "已重做模型位姿",
                              "model.transform": "模型位姿已更新", "import.workpiece": "模型导入完成"}[event.diagnostics["action_id"]])
            elif event.status == "failed":
                self._status(event.diagnostics.get("message") or "位姿历史操作失败")
            elif event.status == "cancelled":
                self._status("位姿历史操作已取消")
        terminal = [key for key, item in self._live_tasks.items() if item.status in {"succeeded", "failed", "cancelled"}]
        for key in terminal[:-256]:
            self._live_tasks.pop(key, None)
        self.availability_changed.emit()
        self._tasks.set_tasks([
            {**item.diagnostics, "task_id": item.task_id, "status": item.status,
             "progress": item.progress, "source": "live"}
            for item in self._live_tasks.values()
        ])
        if (
            self._resources is not None and self._resources.isVisible()
            and event.diagnostics.get("block")
            and event.status in {"succeeded", "failed", "cancelled"}
        ):
            self._resources.request_snapshot()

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
        self._projection_session._sync_projection_target()
        self.availability_changed.emit()

    def record_live_model(self, source: str, block: str) -> None:
        entity_id = f"live:{block}"
        if entity_id not in self.state.entities or self.state.entities[entity_id]["kind"] != "mesh":
            self.state.entities[entity_id] = {
                "entity_id": entity_id, "kind": "mesh", "name": source,
                "source": "live", "block": block,
            }
            self._tree.set_entities(list(self.state.entities.values()))

    def record_projection_target(self, block, source, revision, frame_id, source_path) -> None:
        entity = self.state.entities[f"live:{block}"]
        old_frame_id = entity.get("workpiece_frame_id")
        if old_frame_id is not None and old_frame_id != frame_id:
            self._projection_session.discard_scene_for_model(old_frame_id)
        entity["workpiece_frame_id"] = frame_id
        entity["projection_target"] = (block, source, revision, frame_id, source_path)
        self._projection_session._sync_projection_target()

    def record_live_resource(self, source: str, block: str) -> None:
        entity_id = f"live:{block}"
        if entity_id not in self.state.entities:
            self.state.entities[entity_id] = {
                "entity_id": entity_id, "kind": "resource", "name": source,
                "source": "live", "block": block,
            }
            self._tree.set_entities(list(self.state.entities.values()))

    def select_live_model(self, block: str | None) -> None:
        self.select(f"live:{block}" if block else None)

    def remove_live_model(self, block: str) -> None:
        self._pose_history.pop(block, None)
        entity_id = f"live:{block}"
        entity = self.state.entities.pop(entity_id, None)
        if entity is None:
            return
        self._projection_session.discard_scene_for_model(entity.get("workpiece_frame_id"))
        self._tree.set_entities(list(self.state.entities.values()))
        self.select(None if self.state.selected_id == entity_id else self.state.selected_id)

    def projection_available(self, action) -> bool:
        capability = self._capabilities.get(action)
        return bool(capability and capability.available)

    def _projection_target(self):
        return self._projection_session.target()

    def _open_projection(self, action):
        return self._projection_session._open_projection(action)

    def _invalidate_projection(self, status=None, *, cancel=True):
        return self._projection_session._invalidate_projection(status, cancel=cancel)

    def close_projection(self):
        return self._projection_session.close_projection()

    def _show_projection(self, message: SurfaceProjectionUpdated):
        return self._projection_session._show_projection(message)

    def _edit_projection_annotation(self, annotation_id):
        return self._projection_session._edit_projection_annotation(annotation_id)

    def select_projection_annotation(self, source: str) -> bool:
        return self._projection_session.select_projection_annotation(source)
    def can_cancel_task(self) -> bool:
        task = self._tasks.selected_task()
        capability = self._capabilities.get(TASK_CANCEL_ACTION)
        return bool(capability and capability.available and task and task.get("cancellable"))

    def _block_has_active_task(self, block: str) -> bool:
        return self._resource_busy.get(block, False) or block in self._active_block_tasks or any(
            command.action_id == RESOURCE_RELEASE_ACTION and command.payload.get("block") == block
            for command in self._pending.values()
        )

    def can_change_pose(self, action_id: str) -> bool:
        capability = self._capabilities.get(action_id)
        entity = self.state.entities.get(self.state.selected_id)
        if not capability or not capability.available or not entity or entity.get("kind") != "mesh":
            return False
        if self._pose_context_available is not None and not self._pose_context_available():
            return False
        block = entity["block"]
        _, can_undo, can_redo = self._pose_history.get(block, (-1, False, False))
        return (can_undo if action_id == POSE_UNDO_ACTION else can_redo) and not self._block_has_active_task(block)

    def _release_target(self):
        entity = self.state.entities.get(self.state.selected_id)
        if not entity or "block" not in entity:
            return None
        block = entity["block"]
        return block, entity["name"], self._block_has_active_task(block)

    def can_release_resource(self) -> bool:
        capability = self._capabilities.get(RESOURCE_RELEASE_ACTION)
        target = self._release_target()
        return bool(capability and capability.available and target and not target[2] and not any(
            command.action_id == RESOURCE_RELEASE_ACTION for command in self._pending.values()
        ))

    def _confirm_release(self) -> None:
        target = self._release_target()
        if not target or not self.can_release_resource():
            return
        block, name, _busy = target
        if QMessageBox.question(
            self._window, "删除模型 / 释放资源",
            f"释放「{name}」的动态内存块 {block}？此操作会移除工作台中的对应模型和数据。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        ) == QMessageBox.StandardButton.Yes:
            self._status("已提交资源释放请求，等待服务确认。")
            self.submit(RESOURCE_RELEASE_ACTION, {"block": block})

    def _on_tree_selection(self, entity: dict | None) -> None:
        if self.state.mode == "normal":
            if entity is not None:
                self._on_live_select(entity["name"], entity["block"])
            else:
                self._on_live_select(None, None)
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

    def set_defect_opacity(self, kind: str, opacity: float) -> None:
        self._viewport.set_projection_opacity(kind, opacity)

    def dispatch(self, action_id: str, text: str) -> None:
        if action_id in POSE_HISTORY_ACTIONS:
            if self.can_change_pose(action_id):
                block = self.state.entities[self.state.selected_id]["block"]
                self.submit(action_id, {"block": block})
        elif action_id == RESOURCE_RELEASE_ACTION:
            self._confirm_release()
        elif action_id == TASK_CANCEL_ACTION:
            if self.can_cancel_task():
                self.submit(TASK_CANCEL_ACTION, {"task_id": self._tasks.selected_task()["task_id"]})
        elif action_id in (DEFECT_IMPORT_ACTION, DEFECT_PROJECT_ACTION):
            self._open_projection(action_id)
        elif action_id == "preview.sample":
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
                self._viewport.focus(entity["block"])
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
            progress = task.get("progress")
            fields = [task["task_id"], task["action_id"], f"状态：{task['status']}"]
            if progress is not None:
                fields.append(f"进度：{progress:.0%}")
            if task.get("block"):
                fields.append(f"资源：{task['block']}")
            if task["message"]:
                fields.append(task["message"])
            QMessageBox.information(
                self._window, "任务详情", "\n".join(fields),
            )
        elif action_id == "settings.preferences":
            self._status("显示偏好设置尚未实现。")
        elif action_id in {"edit.undo", "edit.redo", "edit.discard_draft"}:
            self._status("界面草稿撤销尚未实现。")
        else:
            # All non-local actions use the same command/reply boundary. The
            # business layer owns availability and returns one correlated reply.
            self.submit(action_id)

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

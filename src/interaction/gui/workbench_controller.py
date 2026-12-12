"""Coordinate workbench intents and typed results on the GUI thread."""

from __future__ import annotations

from core.contracts.model_messages import MODEL_DISPLAY_CONTROL

from dataclasses import replace
from os import environ
from typing import Any

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QMessageBox

from core.contracts.model_messages import SurfaceProjectionUpdated
from core.contracts.ui_messages import (
    CAPABILITIES_ACTION,
    DEFECT_IMPORT_ACTION,
    DEFECT_PROJECT_ACTION,
    POSE_HISTORY_ACTIONS,
    POSE_PLAYBACK_ACTION,
    POSE_RECEIPT_ACK,
    POSE_RECEIPT_QUERY,
    POSE_SESSION_CLOSE,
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
from ..workflows.workbench_undo_session import WorkbenchUndoSession


_TERMINAL_TASK_STATUSES = {"succeeded", "failed", "cancelled"}


class WorkbenchController(QObject):
    availability_changed = Signal()

    def __init__(
        self, window, interactor, viewport, *, mode, tree, properties, layers,
        path_points, tasks, selection_label, on_live_select, resources=None, on_release=None,
        pose_context_available=None,
    ) -> None:
        super().__init__(window)
        self.state = WorkbenchState(mode=mode)
        self._model_history_enabled = environ.get("ORTPSS_MODEL_HISTORY", "1") != "0"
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
        self._cleared_task_ids: set[str] = set()
        self._active_block_tasks: dict[str, set[str]] = {}
        self._resource_busy: dict[str, bool] = {}
        self._capabilities: dict[str, Capability] = {}
        self._pending: dict[str, UiCommand] = {}
        self._saved_visibility = {}
        self._discarded_frames = set()
        self._opacity_gesture = None
        self._filter_token = None
        self._undo_session = WorkbenchUndoSession(
            self, self.submit, self._status, self.availability_changed.emit,
        )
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
            undo_session=self._undo_session, changed=self.availability_changed.emit,
        )
        tree.entity_selected.connect(
            self._on_tree_selection
        )
        tree.model_visibility_changed.connect(self.set_model_visible)
        tree.entity_clicked.connect(self._on_tree_click)
        tree.expansion_changed.connect(self._on_tree_expansion)
        tree.filter_started.connect(self._begin_tree_filter)
        tree.filter_committed.connect(self._commit_tree_filter)
        layers.layer_visibility_changed.connect(self.set_layer_visible)
        layers.layer_opacity_changed.connect(self.set_layer_opacity)
        layers.defect_opacity_changed.connect(self.set_defect_opacity)
        layers.opacity_started.connect(self._begin_opacity)
        layers.opacity_finished.connect(self._end_opacity)
        layers.defect_annotation_activated.connect(self._edit_projection_annotation)
        tasks.selection_changed.connect(self.availability_changed)
        tasks.clear_finished_requested.connect(self._clear_finished_tasks)
        tasks.set_clear_finished_visible(mode == "normal")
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

    def send_model_display(self, payload: dict) -> bool:
        if self._gateway is None or self.state.mode != "normal":
            return False
        command = self._gateway.create(
            MODEL_DISPLAY_CONTROL, project_id=self.state.project_id,
            ui_generation=self.state.generation, payload=payload, mode=self.state.mode,
        )
        return self._gateway.send(command)

    def load_preview(self, scene_id: str) -> None:
        if self.state.mode != "preview":
            return
        self.state.generation += 1
        self._pending.clear()
        self.submit(PREVIEW_SCENE_ACTION, {"scene_id": scene_id})

    def submit(self, action_id: str, payload: dict | None = None, *, history_move_id: int | None = None,
               model_batch=None) -> str | None:
        if self._gateway is None:
            self._status("请求通路不可用")
            return None
        state = self.state
        payload = dict(payload or {})
        tracked = None
        if state.mode == "normal" and action_id not in (POSE_RECEIPT_QUERY, POSE_RECEIPT_ACK, POSE_SESSION_CLOSE):
            self._viewport.viewport.finish_camera_wheel()
        models = self._undo_session.models
        capability = self._capabilities.get(POSE_PLAYBACK_ACTION)
        model_history_available = self._model_history_enabled and (capability is None or capability.available)
        block = payload.get("block")
        model_play = action_id == POSE_PLAYBACK_ACTION and str(payload.get("pose_operation_id", "")).startswith("model:")
        if state.mode == "normal" and action_id == "import.workpiece":
            if model_history_available and isinstance(payload.get("path"), str) and payload["path"].strip():
                tracked = self._undo_session.prepare_model(action_id, payload, batch=model_batch)
            else:
                tracked = self._undo_session.prepare_import(payload.get("path"))
        elif state.mode == "normal" and (model_play or action_id == RESOURCE_RELEASE_ACTION):
            if model_play and models.replay is not None:
                replay = models.replay
                target = models.playback_capture(replay.remaining[0], replay.send_direction)
            else:
                frame = payload.get("workpiece_frame_id") if payload.get("retained") else None
                target = models.capture(block, retained_frame=frame) if block else None
            if action_id == RESOURCE_RELEASE_ACTION and target is None and type(payload.get("expected_version")) is int:
                target = (block, block, payload["expected_version"], payload.get("workpiece_frame_id"), None)
            if model_play and target is None:
                self._status("模型恢复目标已变化")
                return None
            if model_history_available and target is not None:
                tracked = self._undo_session.prepare_model(action_id, payload, target)
        elif state.mode == "normal" and action_id in (*POSE_HISTORY_ACTIONS, "model.transform", POSE_PLAYBACK_ACTION):
            target = self.state.entities.get(f"live:{block}", {}).get("projection_target")
            if capability is not None and capability.available and target is not None:
                tracked = self._undo_session.prepare_pose(action_id, payload, target, history_move_id)
        command = self._gateway.create(
            action_id,
            project_id=state.project_id,
            entity_ids=(state.selected_id,) if state.selected_id else (),
            ui_generation=state.generation,
            payload=payload,
            mode=state.mode,
        )
        self._pending[command.request_id] = command
        if tracked is not None:
            self._undo_session.track(command.request_id, tracked)
        if action_id == DEFECT_PROJECT_ACTION:
            self._projection_session.begin(command)
        self.availability_changed.emit()
        if not self._gateway.send(command) and self._pending.pop(command.request_id, None):
            self._undo_session.reject(command.request_id)
            self._status("未收到请求回复")
            if action_id == DEFECT_PROJECT_ACTION:
                self._projection_session.reject(command.request_id, "未收到贴面任务回复。")
            self.availability_changed.emit()
        return command.request_id

    def import_workpieces(self, paths) -> None:
        paths = tuple(dict.fromkeys(paths))
        if not paths:
            return
        if len(paths) == 1:
            self.submit("import.workpiece", {"path": paths[0]})
            return
        capability = self._capabilities.get(POSE_PLAYBACK_ACTION)
        if not self._model_history_enabled or (capability is not None and not capability.available):
            for path in paths:
                self.submit("import.workpiece", {"path": path})
            return
        self._viewport.viewport.finish_camera_wheel()
        batch = self._undo_session.models.batch("批量导入 STL", len(paths))
        for path in paths:
            if self.submit("import.workpiece", {"path": path}, model_batch=batch) is None:
                self._undo_session.models._finish_batch(batch)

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
                previous_blocks = {row["block"] for row in self._resources._rows.values()
                                   if not row.get("retained")}
                next_blocks = {row["block"] for row in result.rows if not row.get("retained")}
                self._resource_revision = result.revision
                self._resource_busy = {row["block"]: bool(row.get("busy")) for row in result.rows}
                self._resources.update_snapshot(result.rows, result.history_budget)
                missing = {block for block in previous_blocks - next_blocks
                           if not self._undo_session.models.preserves_frame(block)
                           and not self._undo_session.models.has_retained(block)}
                selected = self.state.entities.get(self.state.selected_id)
                if selected and selected.get("block") in missing:
                    self._on_live_select(None, None)
                for block in missing:
                    self.remove_live_model(block)
                    if self._on_release is not None:
                        self._on_release(block)
                for row in result.rows:
                    if row.get("retained"):
                        continue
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
        if result.action_id in (POSE_RECEIPT_QUERY, POSE_RECEIPT_ACK, POSE_SESSION_CLOSE):
            self._pending.pop(result.request_id, None)
            self._undo_session.handle_control_reply(command, result)
            return True
        if result.action_id == RESOURCE_RELEASE_ACTION and self._undo_session.handle_release_reply(result):
            self._pending.pop(result.request_id, None)
            self.availability_changed.emit()
            return True
        if result.status != "accepted":
            self._undo_session.reject(result.request_id, confirmed=result.status == "rejected")
        if (result.status != "accepted" or result.action_id in (TASK_CANCEL_ACTION, *POSE_HISTORY_ACTIONS)
                or result.action_id in {"import.workpiece", "model.transform", DEFECT_PROJECT_ACTION, POSE_PLAYBACK_ACTION}):
            self._pending.pop(result.request_id, None)
        if result.status == "succeeded" and result.action_id == CAPABILITIES_ACTION:
            self._capabilities = {
                entry["action_id"]: Capability(**entry)
                for entry in result.payload["capabilities"]
            }
            display = self._capabilities.get(MODEL_DISPLAY_CONTROL)
            if display is not None and display.available:
                self._window._model_display.start()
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
                self._projection_session.reject(result.request_id, result.message)
        elif result.action_id in (*POSE_HISTORY_ACTIONS, "model.transform", "import.workpiece", POSE_PLAYBACK_ACTION) and result.status == "accepted":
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
            or previous.status in _TERMINAL_TASK_STATUSES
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
                    self._resource_busy.pop(block, None)
        if block and "can_undo" in event.diagnostics:
            sequence, _, _ = self._pose_history.get(block, (-1, False, False))
            if event.diagnostics.get("version", 0) >= sequence:
                self._pose_history[block] = (
                    event.diagnostics.get("version", 0), event.diagnostics["can_undo"], event.diagnostics["can_redo"],
                )
        if event.diagnostics.get("action_id") == POSE_PLAYBACK_ACTION:
            has_receipt = isinstance(event.diagnostics.get("pose_receipt"), dict)
            if event.status == "failed" and not has_receipt:
                self._status(event.diagnostics.get("message") or event.diagnostics.get("reason") or "模型位姿恢复失败")
            elif event.status == "cancelled" and not has_receipt:
                self._status("模型位姿恢复已取消")
        elif event.diagnostics.get("action_id") in (*POSE_HISTORY_ACTIONS, "model.transform", "import.workpiece"):
            if event.status == "succeeded":
                self._status({POSE_UNDO_ACTION: "已撤销模型位姿", "model.pose.redo": "已重做模型位姿",
                              "model.transform": "模型位姿已更新", "import.workpiece": "模型导入完成"}[event.diagnostics["action_id"]])
            elif event.status == "failed":
                self._status(event.diagnostics.get("message") or "位姿历史操作失败")
            elif event.status == "cancelled":
                self._status("位姿历史操作已取消")
        self._undo_session.handle_task(event)
        terminal = [key for key, item in self._live_tasks.items() if item.status in _TERMINAL_TASK_STATUSES]
        for key in terminal[:-256]:
            self._live_tasks.pop(key, None)
            self._cleared_task_ids.discard(key)
            self._projection_session.forget_task(key)
        self.availability_changed.emit()
        self._refresh_live_task_panel()
        if (
            self._resources is not None and self._resources.isVisible()
            and event.diagnostics.get("block")
            and event.status in _TERMINAL_TASK_STATUSES
        ):
            self._resources.request_snapshot()

    def _clear_finished_tasks(self) -> None:
        if self.state.mode != "normal":
            return
        # Keep the bounded event cache for reconciliation and late-event rejection.
        self._cleared_task_ids.update(
            item.task_id for item in self._live_tasks.values() if item.status in _TERMINAL_TASK_STATUSES
        )
        self._refresh_live_task_panel()

    def _refresh_live_task_panel(self) -> None:
        visible = [item for item in self._live_tasks.values() if item.task_id not in self._cleared_task_ids]
        self._tasks.set_clear_finished_enabled(any(item.status in _TERMINAL_TASK_STATUSES for item in visible))
        self._tasks.set_tasks([
            {**item.diagnostics, "task_id": item.task_id, "status": item.status,
             "progress": item.progress, "source": "live"}
            for item in visible
        ])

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
                "source": "live", "block": block, "visible": True,
            }
            self._tree.set_entities(list(self.state.entities.values()))

    def set_model_visible(self, block: str, visible: bool) -> None:
        self._viewport.viewport.finish_camera_wheel()
        entity = self.state.entities.get(f"live:{block}")
        if not entity or entity.get("kind") != "mesh" or entity.get("source") != "live":
            return
        before, visible = entity.get("visible", True), bool(visible)
        if before == visible:
            return
        if self._apply_model_visibility(block, entity, visible):
            frame = entity.get("workpiece_frame_id")
            self._undo_session.history.record(
                f'{"显示" if visible else "隐藏"} {entity["name"]}',
                lambda: self._restore_model_visibility(block, frame, before),
                lambda: self._restore_model_visibility(block, frame, visible),
                dependencies=(("workpiece", block, frame),),
            )
            self.availability_changed.emit()

    def _restore_model_visibility(self, block, frame, visible) -> bool:
        entity = self.state.entities.get(f"live:{block}")
        return bool(entity and entity.get("workpiece_frame_id") == frame
                    and self._apply_model_visibility(block, entity, visible))

    def _apply_model_visibility(self, block, entity, visible) -> bool:
        entity["visible"] = visible
        self._tree.set_model_visible(entity["entity_id"], entity["visible"])
        self._viewport.set_model_visible(block, entity["visible"])
        self._window._model_display.visibility_changed(block, entity["visible"])
        return True

    def record_projection_target(self, block, source, revision, frame_id, source_path) -> None:
        entity = self.state.entities[f"live:{block}"]
        old_frame_id = entity.get("workpiece_frame_id")
        if old_frame_id is not None and old_frame_id != frame_id:
            models = self._undo_session.models
            if models.preserves_frame(block) or models.presentations.get((block, frame_id)) == revision:
                self._saved_visibility[(block, old_frame_id)] = entity.get("visible", True)
            else:
                self._discard_saved_frames(block, (old_frame_id,))
        entity["visible"] = self._saved_visibility.get((block, frame_id), entity.get("visible", True))
        entity["workpiece_frame_id"] = frame_id
        entity["projection_target"] = (block, source, revision, frame_id, source_path)
        self._tree.set_model_visible(entity["entity_id"], entity["visible"])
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

    def remove_live_model(self, block: str, *, retain=False) -> None:
        self._pose_history.pop(block, None)
        entity_id = f"live:{block}"
        entity = self.state.entities.pop(entity_id, None)
        if entity is None:
            return
        frame = entity.get("workpiece_frame_id")
        if retain:
            self._saved_visibility[(block, frame)] = entity.get("visible", True)
        else:
            self._discard_saved_frames(block, (frame,))
        self._tree.set_entities(list(self.state.entities.values()))
        self.select(None if self.state.selected_id == entity_id else self.state.selected_id)

    def _detach_model_presentation(self, block, version, *, defer_selection=False):
        self.remove_live_model(block, retain=True)
        self._window._remove_released_model(block, retained_version=version)

    def _discard_saved_frames(self, block, frames):
        for frame in frames:
            self._discarded_frames.add((block, frame))
            self._saved_visibility.pop((block, frame), None)
            self._undo_session.models.presentations.pop((block, frame), None)
            self._undo_session.invalidate_workpiece(block, frame)
            self._projection_session.discard_scene_for_model(frame)

    def _accept_model_release(self, block, receipt):
        frames = set(receipt.get("removed_frames", ()))
        frames.update(receipt.get("invalidated_frames", ()))
        if frame := receipt.get("workpiece_frame_id"):
            frames.add(frame)
        if thickness := getattr(self._window, "_thickness", None):
            for frame in frames:
                thickness.forget(block, frame)
        self._discard_saved_frames(block, frames)
        if isinstance(revision := receipt.get("resource_revision"), int):
            self._resource_revision = max(self._resource_revision, revision)
        retained = receipt.get("retained_release", False)
        if not retained:
            self.remove_live_model(block)
            self._on_release(block)
        if self._resources is not None:
            self._resources.remove_block(block, retained_frame=receipt.get("workpiece_frame_id") if retained else None)
            self._resources.request_snapshot()
        self._status("已释放所选模型及相关恢复记录")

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

    def can_rerun_task(self) -> bool:
        task = self._tasks.selected_task()
        return bool(self.state.mode == "normal" and task and task.get("status") == "cancelled"
                    and self._projection_session.can_rerun(task["task_id"]))

    def _block_has_active_task(self, block: str) -> bool:
        return self._resource_busy.get(block, False) or block in self._active_block_tasks or any(
            command.action_id == RESOURCE_RELEASE_ACTION and command.payload.get("block") == block
            for command in self._pending.values()
        )

    def _refresh_workbench_resources(self) -> None:
        if self._resources is not None:
            self._resources.request_snapshot()

    def _reconcile_pose_task(self, request_id: str, block: str, receipt: dict) -> None:
        event = self._live_tasks.get(request_id)
        if event is None or event.status in _TERMINAL_TASK_STATUSES:
            return
        diagnostics = {**event.diagnostics, "block": block, "cancellable": False}
        menu = receipt.get("menu_snapshot")
        if menu is not None:
            diagnostics.update(
                version=receipt["version"], can_undo=menu["cursor"] > 0,
                can_redo=menu["cursor"] < len(menu["ordered_ids"]),
            )
        reason = receipt.get("reason")
        if receipt.get("committed") or reason == "identity_transform":
            status = "succeeded"
        else:
            status = "cancelled" if reason == "任务已取消" else "failed"
            diagnostics["message"] = reason
        self._update_task(replace(event, status=status, sequence=event.sequence + 1, diagnostics=diagnostics))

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
        resource = self._resources.selected_resource() if self._resources is not None else None
        if resource and resource.get("retained"):
            block = resource["block"]
            return block, resource["source"], self._block_has_active_task(block)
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
        resource = self._resources.selected_resource() if self._resources is not None else None
        payload = {"block": block}
        if resource and resource.get("retained") and resource["block"] == block:
            payload.update(retained=True, workpiece_frame_id=resource.get("workpiece_frame_id"),
                           expected_version=resource["version"])
        elif captured := self._undo_session.models.capture(block):
            payload.update(workpiece_frame_id=captured[3], expected_version=captured[2])
        message = (f"立即释放「{name}」的动态内存块 {block}？对应模型、位姿和可恢复历史将被销毁。"
                   if self._model_history_enabled else
                   f"释放「{name}」的动态内存块 {block}？此操作会移除工作台中的对应模型和数据。")
        if QMessageBox.question(
            self._window, "删除模型 / 释放资源",
            message,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        ) == QMessageBox.StandardButton.Yes:
            self._status("已提交资源释放请求，等待服务确认。")
            self.submit(RESOURCE_RELEASE_ACTION, payload)

    def can_remove_model(self):
        entity = self.state.entities.get(self.state.selected_id)
        capability = self._capabilities.get(POSE_PLAYBACK_ACTION)
        return bool(self._model_history_enabled and capability and capability.available
                    and entity and entity.get("projection_target")
                    and not self._block_has_active_task(entity["block"]))

    def confirm_model_history_close(self):
        models = self._undo_session.models
        if models.replay is not None:
            self._status("模型历史仍在核对，请等待这次恢复结束")
            return False
        if not models.retained:
            return True
        names = "\n".join((target[4] or target[1]) for target in models.retained.values())
        return QMessageBox.question(
            self._window, "结束模型恢复会话",
            f"关闭会话将释放以下保留后台模型及其恢复记录。\n{names}\n确认关闭？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        ) == QMessageBox.StandardButton.Yes

    def _on_tree_selection(self, entity: dict | None) -> None:
        if self.state.mode == "normal":
            select = self.select_user_model if self._tree.tree.handling_input else self._on_live_select
            select(entity["name"] if entity else None, entity["block"] if entity else None)
            return
        self.select(entity["entity_id"] if entity else None)

    def _on_tree_expansion(self, entity_id, expanded):
        entity = self.state.entities.get(entity_id)
        if self.state.mode != "normal" or entity is None:
            return
        self._viewport.viewport.finish_camera_wheel()
        label = f'{"展开" if expanded else "收起"} {entity["name"]}'
        dependency = ("workpiece", entity["block"], entity.get("workpiece_frame_id"))
        self._undo_session.record_value(label, not expanded, expanded,
                                        lambda value: self._tree.set_entity_expanded(entity_id, value),
                                        dependencies=(dependency,))

    def _on_tree_click(self, entity_id):
        if self.state.mode == "normal" and self.state.selected_id == entity_id:
            self._viewport.viewport.finish_camera_wheel()
            self._undo_session.selection_changed()

    def _begin_tree_filter(self):
        if self.state.mode == "normal":
            self._viewport.viewport.finish_camera_wheel()
            self._filter_token = self._undo_session.history.reserve("筛选工程资源")

    def _commit_tree_filter(self, before, after):
        token, self._filter_token = self._filter_token, None
        if token is not None:
            self._undo_session.record_value("筛选工程资源", before, after, self._tree.set_filter_text, token=token)

    def _selection_identity(self):
        entity = self.state.entities.get(self.state.selected_id)
        return (entity["entity_id"], entity.get("workpiece_frame_id")) if entity else None

    def select_user_model(self, source, block) -> None:
        self._viewport.viewport.finish_camera_wheel()
        before = self._selection_identity()
        self._on_live_select(source, block)
        after = self._selection_identity()
        self._undo_session.selection_changed()
        if before == after:
            return
        dependencies = self._selection_dependencies(before, after)
        entity = self.state.entities.get(self.state.selected_id)
        label = f'选择 {entity["name"]}' if entity else "取消选择"
        if self._undo_session.models.replay is not None:
            token = self._undo_session.history.reserve(label, dependencies)
            before_ref = [before]
            self._undo_session.models.selection_write(token, before_ref, after)
            self._undo_session.record_value(label, before, after, self._restore_selection,
                                            token=token, before_ref=before_ref)
        else:
            self._undo_session.record_value(label, before, after, self._restore_selection, dependencies=dependencies)

    @staticmethod
    def _selection_dependencies(before, after):
        return [
            ("workpiece", identity[0].removeprefix("live:"), identity[1])
            for identity in (before, after) if identity is not None
        ]

    def _restore_selection(self, identity) -> bool:
        if identity is not None:
            entity = self.state.entities.get(identity[0])
            if entity is None or entity.get("workpiece_frame_id") != identity[1]:
                return False
            self._on_live_select(entity["name"], entity["block"])
        else:
            self._on_live_select(None, None)
        self._undo_session.selection_changed()
        return True

    def set_layer_visible(self, layer_id: str, visible: bool) -> None:
        layer = self.state.layers.get(layer_id)
        if layer is None:
            return
        before = layer["visible"]
        self._apply_layer_visibility(layer_id, visible)
        if self.state.mode == "normal":
            self._viewport.viewport.finish_camera_wheel()
            self._undo_session.record_value(f'{"显示" if visible else "隐藏"} {layer["name"]}', before, visible,
                                            lambda value: self._apply_layer_visibility(layer_id, value))

    def _apply_layer_visibility(self, layer_id, visible) -> bool:
        if layer_id not in self.state.layers:
            return False
        self.state.layers[layer_id]["visible"] = visible
        self._layers.sync_layer_visibility(layer_id, visible)
        self._viewport.set_layer_visible(layer_id, visible)
        selected = self.state.entities.get(self.state.selected_id)
        if selected and selected.get("layer_id") == layer_id:
            self._viewport.set_selected(self.state.selected_id if visible else None)
        return True

    def set_layer_opacity(self, layer_id: str, opacity: float) -> None:
        self._set_opacity("layer", layer_id, opacity)

    def set_defect_opacity(self, kind: str, opacity: float) -> None:
        self._set_opacity("defect", kind, opacity)

    def _opacity(self, section, key):
        if section == "defect":
            return self._viewport.projection_opacity(key)
        layer = self.state.layers.get(key)
        return layer["opacity"] if layer is not None else None

    def _opacity_label(self, section, key):
        if section == "defect":
            name = {"point": "缺陷点", "contour": "轮廓线"}[key]
        else:
            name = self.state.layers[key]["name"]
        return f"调整{name}不透明度"

    def _set_opacity(self, section, key, opacity):
        before = self._opacity(section, key)
        if before is None:
            return
        self._apply_opacity(section, key, opacity)
        if self.state.mode == "normal" and self._opacity_gesture is None:
            self._viewport.viewport.finish_camera_wheel()
            self._record_opacity(section, key, before, opacity)

    def _apply_opacity(self, section, key, opacity) -> bool:
        if self._opacity(section, key) is None:
            return False
        if section == "defect":
            self._viewport.set_projection_opacity(key, opacity)
        else:
            self.state.layers[key]["opacity"] = opacity
            self._viewport.set_layer_opacity(key, opacity)
        self._layers.sync_opacity(section, key, opacity)
        return True

    def _begin_opacity(self, section, key):
        before = self._opacity(section, key)
        if self.state.mode == "normal" and before is not None:
            self._viewport.viewport.finish_camera_wheel()
            token = self._undo_session.history.reserve(self._opacity_label(section, key))
            self._opacity_gesture = (section, key, before, token)
            self.availability_changed.emit()

    def _end_opacity(self, section, key, cancelled):
        gesture = self._opacity_gesture
        if gesture is None or gesture[:2] != (section, key):
            return
        self._opacity_gesture = None
        before, token = gesture[2:]
        self._record_opacity(section, key, before, before if cancelled else self._opacity(section, key), token)
        self.availability_changed.emit()

    def _record_opacity(self, section, key, before, after, token=None):
        self._undo_session.record_value(self._opacity_label(section, key), before, after,
                                        lambda value: self._apply_opacity(section, key, value), token=token)

    def dispatch(self, action_id: str, text: str) -> None:
        self._viewport.viewport.finish_camera_wheel()
        if action_id in ("history.undo", "history.redo"):
            self._undo_session.move(action_id.rsplit(".", 1)[1])
        elif action_id in POSE_HISTORY_ACTIONS:
            if self.can_change_pose(action_id):
                block = self.state.entities[self.state.selected_id]["block"]
                self.submit(action_id, {"block": block})
        elif action_id == RESOURCE_RELEASE_ACTION:
            self._confirm_release()
        elif action_id == "resource.remove" and self.can_remove_model():
            entity = self.state.entities[self.state.selected_id]
            self.submit(POSE_PLAYBACK_ACTION, {
                "block": entity["block"], "pose_operation_id": "model:remove", "direction": "redo",
            })
        elif action_id == TASK_CANCEL_ACTION:
            if self.can_cancel_task():
                self.submit(TASK_CANCEL_ACTION, {"task_id": self._tasks.selected_task()["task_id"]})
        elif action_id == "task.rerun":
            if self.can_rerun_task():
                self._projection_session.rerun(self._tasks.selected_task()["task_id"])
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
            self._change_camera("适配视图", self._viewport.fit)
        elif action_id == "view.reset_camera":
            self._change_camera("重置视角", self._viewport.reset_camera)
        elif action_id == "view.locate_selection":
            entity = self.state.entities.get(self.state.selected_id)
            if entity is None:
                self._status("请在项目树选择一个可视对象")
            elif self.state.mode == "normal":
                self._change_camera(f'定位 {entity["name"]}', lambda: self._viewport.focus(entity["block"]))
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

    def _change_camera(self, label, operate):
        viewport = self._viewport.viewport
        before = viewport.camera_state()
        result = operate()
        after = viewport.camera_state()
        if self.state.mode == "normal" and before is not None and after is not None and result is not False:
            self._undo_session.record_camera(viewport, before, after, label=label)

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

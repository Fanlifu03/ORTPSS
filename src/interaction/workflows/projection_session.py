"""GUI-thread owner for the defect projection dialog and presentation session."""
from __future__ import annotations

from core.contracts.ui_messages import DEFECT_IMPORT_ACTION, DEFECT_PROJECT_ACTION, TASK_CANCEL_ACTION, UiCommand, TaskEvent
from business.projection_request_use_case import ProjectionIntent, ProjectionRequestUseCase
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QWidget


class ProjectionSessionCoordinator:
    """Owns Qt dialog/timer and projection presentation; host provides UI state."""
    def __init__(self, parent: QWidget, *, window, state, layers, viewport, submit, status,
                 capability, drop_pending):
        self.state = state
        self._window = window
        self._layers = layers
        self._viewport = viewport
        self._projection_timeout = QTimer(parent)
        self._projection_timeout.setSingleShot(True)
        self._projection_timeout.setInterval(120_000)
        self._projection_timeout.timeout.connect(self._on_projection_timeout)
        self._drop_pending = drop_pending
        self._submit_command = submit
        self._status = status
        self._projection_available = capability
        self.dialog = None
        self._dialogs = {}
        self._results = {}
        self._active_target = None
        self.request = None
        self.result = None
        self.layer_state = "当前未选择工件，也未载入缺陷场景。"
        self._projection_use_case = ProjectionRequestUseCase()

    def begin(self, command: UiCommand) -> None:
        if self._projection_use_case.track_command(command):
            self.request = command.request_id
            self._projection_timeout.start()

    def on_task(self, event: TaskEvent) -> None:
        if event.request_id != self.request or event.diagnostics.get("action_id") != DEFECT_PROJECT_ACTION:
            return
        self._projection_use_case.correlate_task(event.request_id, event.task_id)
        if self.dialog is None:
            return
        if event.status in {"queued", "running", "cancelling"} and self.result is None:
            message = {"queued": "贴面任务已排队。", "running": "正在计算贴面…",
                       "cancelling": "正在取消贴面任务…"}[event.status]
            self.dialog.set_status(message)
            self._set_layer_state(message)
        elif event.status in {"failed", "cancelled"}:
            message = event.diagnostics.get("message") or (
                "贴面任务失败。" if event.status == "failed" else "贴面任务已取消。"
            )
            self._invalidate_projection(message, cancel=False)
            self._set_layer_state(f"贴面任务{'失败' if event.status == 'failed' else '已取消'}：{message}")
        elif event.status == "succeeded":
            self._projection_timeout.stop()
            self.dialog.set_busy(False)

    def target(self):
        return self.state.entities.get(self.state.selected_id, {}).get("projection_target")

    def _sync_projection_target(self) -> None:
        target = self.target()
        if target == self._active_target:
            return
        self._stop_projection_request()
        if self.dialog is not None:
            self.dialog.set_active(False)
            self.dialog.set_busy(False)
            if target is None or self._active_target is None or target[3] != self._active_target[3]:
                self.dialog.hide()
        self._viewport.clear_projection()
        self._active_target = target
        self.dialog = self.result = None
        if target is None:
            self._layers.set_defect_annotations()
            self._set_layer_state("当前未选择工件，也未载入缺陷场景。")
            return
        frame_id = target[3]
        dialog = self._dialogs.get(frame_id)
        if dialog is not None and dialog.target != target:
            self._results.pop(frame_id, None)
            dialog.clear_scene()
            dialog.set_target(target)
            dialog.set_status("贴面结果已失效，请载入当前版本场景")
        self.dialog = dialog
        self.result = self._results.get(frame_id)
        if self.dialog is not None:
            self.dialog.set_active(True)
        if self.result is not None and not (
            self.result.project_id == self.state.project_id
            and self.result.ui_generation == self.state.generation
            and (self.result.block, self.result.mesh_revision, self.result.workpiece_frame_id)
            == (target[0], target[2], target[3])
        ):
            self._results.pop(frame_id, None)
            self.result = None
        if self.dialog is not None and self.result is not None:
            self._render_projection(self.result, announce=False)
        elif self.dialog is not None and self.dialog.has_scene:
            self._populate_defect_layers(None)
            self._set_layer_state(f"缺陷场景已载入（{len(self.dialog.annotation_labels())} 个标注），尚未完成贴面计算。")
        else:
            self._layers.set_defect_annotations()
            self._set_layer_state(f"已选择工件：{target[1]}。尚未载入缺陷场景。")

    def _set_layer_state(self, message: str) -> None:
        self.layer_state = message
        if not self.state.layers:
            self._layers.set_empty_message(message)

    def _on_defect_scene_loaded(self, scene: dict) -> None:
        if self.dialog is None or self._active_target is None:
            return
        self._submit_command(DEFECT_IMPORT_ACTION, {"scene": scene})
        self._set_layer_state(f"缺陷场景已载入（{len(scene.get('annotations', []))} 个标注），尚未完成贴面计算。")

    def discard_scene_for_model(self, frame_id) -> None:
        if frame_id is None:
            return
        dialog = self._dialogs.pop(frame_id, None)
        self._results.pop(frame_id, None)
        if self._active_target is not None and self._active_target[3] == frame_id:
            self._stop_projection_request()
            self._active_target = None
            self.dialog = self.result = None
            self._viewport.clear_projection()
            self._layers.set_defect_annotations()
            self._set_layer_state("当前未选择工件，也未载入缺陷场景。")
        if dialog is not None:
            dialog.set_active(False)
            dialog.clear_scene()
            dialog.close()
            dialog.deleteLater()

    def _open_projection(self, action) -> None:
        if not self._projection_available(action):
            return
        self._sync_projection_target()
        if self._active_target is None:
            self._set_layer_state("请先选择可贴面的工件。")
            return
        if self.dialog is None:
            from ..gui.defect_projection_dialog import DefectProjectionDialog

            dialog = DefectProjectionDialog(self._window)
            dialog.set_target(self._active_target)
            dialog.set_active(True)
            frame_id = self._active_target[3]
            self._dialogs[frame_id] = dialog
            self.dialog = dialog
            dialog.scene_loaded.connect(lambda scene, d=dialog: self._on_defect_scene_loaded(scene) if self.dialog is d else None)
            dialog.inputs_changed.connect(lambda d=dialog: self._projection_inputs_changed() if self.dialog is d else None)
            dialog.projection_requested.connect(lambda scene, d=dialog: self._submit_projection(scene) if self.dialog is d else None)
        dialog = self.dialog
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()
        if action == DEFECT_IMPORT_ACTION:
            dialog.choose_scene()

    def _submit_projection(self, scene: dict) -> None:
        target = self.target()
        if target is None:
            return
        block, _source, revision, frame_id, _path = target
        self._invalidate_projection()
        self.dialog.set_busy(True)
        self.dialog.set_status("正在提交贴面任务…")
        self._set_layer_state("贴面计算正在提交…")
        if self._projection_use_case is not None:
            intent = ProjectionIntent(block, revision, frame_id, scene)
            self._submit_command(DEFECT_PROJECT_ACTION, intent.to_payload())

    def _projection_inputs_changed(self) -> None:
        if self.dialog is None or not self.dialog.has_scene:
            return
        self._invalidate_projection("标注或相机已更改。请重新计算贴面。")
        self._set_layer_state("标注或相机已更改，贴面结果已失效。请重新计算。")

    def _on_projection_timeout(self) -> None:
        self._invalidate_projection("贴面任务超时。请重新计算。")

    def _invalidate_projection(self, status=None, *, cancel=True) -> None:
        self._stop_projection_request(cancel=cancel)
        if self._active_target:
            self._results.pop(self._active_target[3], None)
        self.result = None
        self._viewport.clear_projection()
        scene_loaded = self.dialog.has_scene if self.dialog is not None else False
        if not scene_loaded:
            self._layers.set_defect_annotations()
        else:
            self._populate_defect_layers(None)
        if self.dialog is not None:
            self.dialog.set_busy(False)
            self.dialog.set_projection_coordinates(None)
            if status:
                self.dialog.set_status(status)
                if "失效" in status or "更改" in status:
                    self._set_layer_state(f"贴面结果已失效：{status}")

    def _stop_projection_request(self, *, cancel=True) -> None:
        request, self.request = self.request, None
        if request is not None:
            self._drop_pending(request)
        if request is not None:
            if cancel and self.result is None:
                payload = self._projection_use_case.cancel_payload(request)
                if payload is not None:
                    self._submit_command(TASK_CANCEL_ACTION, payload)
            else:
                self._projection_use_case.forget(request)
        self._projection_timeout.stop()

    def close_projection(self) -> None:
        self._invalidate_projection()
        for dialog in self._dialogs.values():
            dialog.set_active(False)
            dialog.close()
            dialog.deleteLater()
        self._dialogs.clear()
        self._results.clear()
        self.dialog = self.result = self._active_target = None

    def _show_projection(self, message: SurfaceProjectionUpdated) -> None:
        target = self.target()
        if (self.state.mode != "normal" or self.dialog is None or target is None
                or message.request_id != self.request
                or message.project_id != self.state.project_id or message.ui_generation != self.state.generation
                or (message.block, message.mesh_revision, message.workpiece_frame_id) != (target[0], target[2], target[3])):
            return
        if self._projection_use_case.accept_result(message).status != "accepted":
            return
        self.result = message
        self._results[target[3]] = message
        self._projection_timeout.stop()
        self._render_projection(message)

    def _render_projection(self, message: SurfaceProjectionUpdated, *, announce=True):
        result = message.result
        points, contours = result["points"], result["contours"]
        hit = sum(point["status"] == "hit" for point in points)
        details = []
        for point in points:
            status = point["status"]
            reason = self._friendly_projection_reason(point.get("reason"))
            details.append(f"{point['annotation_id']}  {status}  {reason}".rstrip())
        for contour in contours:
            details.append(f"{contour['annotation_id']}  {contour['status']}")
            for ring in contour["rings"]:
                reasons = sorted({seg["reason"] for seg in ring["segments"] if seg.get("reason")})
                reason = " / ".join(reasons) or ring.get("reason") or ""
                details.append(f"  {ring['ring_id']}  {ring['status']}  {self._friendly_projection_reason(reason)}".rstrip())
        displayed = self._viewport.show_projection(result)
        summary = f"贴面 {result['status']} · 点命中 {hit}/{len(points)} · 轮廓 {len(contours)}"
        if not displayed:
            summary += " · 3D 视口不可用"
        self._set_layer_state(f"贴面已完成 · 点命中 {hit}/{len(points)} · 轮廓 {len(contours)}。")
        self.dialog.set_status(summary, details)
        self.dialog.set_projection_coordinates(result, format_reason=self._friendly_projection_reason)
        self._populate_defect_layers(result)
        if announce:
            self._status(summary)

    def _populate_defect_layers(self, result):
        entries = []
        if result is None:
            labels = self.dialog.annotation_labels() if self.dialog is not None else ()
            for annotation in labels:
                entries.append({"id": annotation["id"], "kind": annotation["kind"],
                                "status": "待计算",
                                "reason": "重新计算后更新" if annotation["kind"] == "point" else ""})
            self._layers.set_defect_annotations("待计算", "待计算", entries)
            return

        points = result["points"]
        contours = result["contours"]
        for point in points:
            entries.append({"id": point["annotation_id"], "kind": "point", "status": point["status"],
                            "reason": self._friendly_projection_reason(point.get("reason")),
                            "details": str(point)})
        for item in contours:
            statuses = [ring.get("status", "") for ring in item.get("rings", [])]
            reasons = {seg.get("reason") for ring in item.get("rings", [])
                       for seg in ring.get("segments", []) if seg.get("reason")}
            reason = self._friendly_projection_reason(item.get("reason") or next(iter(reasons), None))
            entries.append({"id": item["annotation_id"], "kind": "contour",
                            "status": item.get("status", "未计算"), "reason": reason,
                            "details": f"{item.get('status', '')} {', '.join(statuses)}"})
        phit = sum(p["status"] == "hit" for p in points)
        cvalid = sum(c["status"].startswith("valid") for c in contours)
        self._layers.set_defect_annotations(f"{phit}/{len(points)} 命中", f"{cvalid}/{len(contours)} 有效", entries)

    @staticmethod
    def _friendly_projection_reason(reason):
        if not reason:
            return ""
        translations = {"depth_discontinuity": "深度不连续", "face_discontinuity": "面片不连续",
                        "out_of_bounds": "超出范围", "geometry_miss": "未命中几何体",
                        "budget_exceeded": "计算预算耗尽", "no_forward_intersection": "前向无交点",
                        "pixel_out_of_bounds": "像素超出范围", "degenerate_front_face": "正面退化",
                        "sample_budget_exhausted": "采样预算耗尽", "insufficient_vertices": "顶点不足",
                        "distortion_not_invertible": "畸变反解失败，请检查标定参数与像素坐标"}
        return translations.get(reason, str(reason).replace("_", " "))

    def _edit_projection_annotation(self, annotation_id):
        if self.dialog is None:
            return
        self.dialog.show()
        self.dialog.raise_()
        self.dialog.activateWindow()
        self.dialog.highlight_annotation(annotation_id)

    def select_projection_annotation(self, source: str) -> bool:
        annotation_id = self._viewport.projection_annotation(source)
        if annotation_id is None:
            return False
        selected = self._layers.select_defect_annotation(annotation_id)
        if self.dialog is not None and self.dialog.isVisible():
            self.dialog.highlight_annotation(annotation_id)
        return selected

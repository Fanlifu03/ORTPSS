"""GUI-thread owner for projection drafts, computations and presentation."""
from __future__ import annotations

from dataclasses import dataclass, replace

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QWidget

from business.projection_request_use_case import ProjectionIntent, ProjectionRequestUseCase
from core.contracts.model_messages import SurfaceProjectionUpdated
from core.contracts.surface_projection import scene_mesh_revision
from core.contracts.ui_messages import DEFECT_IMPORT_ACTION, DEFECT_PROJECT_ACTION, TASK_CANCEL_ACTION, TaskEvent, UiCommand
from ..gui.defect_projection_dialog import DefectProjectionDialog, ProjectionDraft, scene_signature

_STALE = "贴面结果已失效。场景绑定的是旧网格，请载入匹配当前工件及版本的场景。"
_RESTORED = "输入已恢复，可重新计算。"


@dataclass(frozen=True)
class ProjectionState:
    draft: ProjectionDraft | None = None
    result: SurfaceProjectionUpdated | None = None
    result_signature: str | None = None


@dataclass
class ProjectionRun:
    request_id: str
    intent: ProjectionIntent
    signature: str
    token: int
    before: ProjectionState
    output: SurfaceProjectionUpdated | None = None
    succeeded: bool = False


class ProjectionSessionCoordinator:
    """Keep workpiece drafts independent from the results valid for the active mesh."""
    def __init__(self, parent: QWidget, *, window, state, layers, viewport, submit, status,
                 capability, drop_pending, undo_session, changed):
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
        self._undo_session = undo_session
        self._changed = changed
        self._dialogs = {}
        self._states = {}
        self._previous_drafts = {}
        self._superseded_runs = {}
        self._cancelled_runs = {}
        self._active_target = None
        self._run = None
        self._edit = None
        self.dialog = None
        self.result = None
        self.layer_state = "当前未选择工件，也未载入缺陷场景。"
        self._projection_use_case = ProjectionRequestUseCase()

    @property
    def request(self):
        return self._run.request_id if self._run else None

    def target(self):
        return self.state.entities.get(self.state.selected_id, {}).get("projection_target")

    @staticmethod
    def _matches_target(intent, target):
        return target is not None and (intent.block, intent.mesh_revision, intent.frame_id) == (
            target[0], target[2], target[3],
        )

    @staticmethod
    def _dependencies(target):
        return (("workpiece", target[0], target[3]),)

    def _current_state(self, frame):
        return self._states.get(frame, ProjectionState())

    @staticmethod
    def _input_identity(draft):
        return (draft.source_path, draft.image_key, draft.input_signature) if draft is not None else None

    def begin(self, command: UiCommand) -> None:
        target = self.target()
        if self.dialog is None or target is None or command.action_id != DEFECT_PROJECT_ACTION:
            return
        payload = command.payload
        intent = ProjectionIntent(payload.get("block"), payload.get("mesh_revision"),
                                  payload.get("workpiece_frame_id"), payload.get("scene"))
        if (not self._matches_target(intent, target) or not self.dialog.binding_valid
                or not isinstance(intent.scene, dict)):
            return
        before = self._current_state(target[3])
        try:
            signature = scene_signature(intent.scene)
        except (TypeError, ValueError):
            return
        if before.draft is None or before.draft.input_signature != signature:
            return
        self._stop_projection_request()
        if not self._projection_use_case.track_command(command):
            return
        token = self._undo_session.history.reserve("计算缺陷贴面", self._dependencies(target))
        self._run = ProjectionRun(command.request_id, intent, signature, token, before)
        self.dialog.set_busy(True)
        self._present_status("正在提交贴面任务…")
        self._projection_timeout.start()

    def on_task(self, event: TaskEvent) -> None:
        if event.diagnostics.get("action_id") != DEFECT_PROJECT_ACTION:
            return
        run = self._run
        if run is None or event.request_id != run.request_id:
            if event.status in {"succeeded", "failed", "cancelled"}:
                superseded = self._superseded_runs.pop(event.request_id, None)
                if superseded is not None and event.status == "cancelled":
                    self._cancelled_runs[event.task_id] = superseded
            return
        self._projection_use_case.correlate_task(event.request_id, event.task_id)
        if event.status == "succeeded":
            run.succeeded = True
            self._finish_projection(run)
        elif event.status in {"queued", "running", "cancelling"}:
            self._present_status({"queued": "贴面任务已排队。", "running": "正在计算贴面…",
                                  "cancelling": "正在取消贴面任务…"}[event.status])
        elif event.status in {"failed", "cancelled"}:
            if event.status == "cancelled":
                self._cancelled_runs[event.task_id] = run.intent, self._input_identity(run.before.draft)
                message = "贴面任务已取消，执行进度无法恢复。可在任务面板重跑。"
                self._status(message)
            else:
                message = event.diagnostics.get("message") or "贴面任务失败。"
            self.reject(run.request_id, message)

    def can_rerun(self, task_id):
        return task_id in self._cancelled_runs and self._projection_available(DEFECT_PROJECT_ACTION)

    def forget_task(self, task_id):
        self._cancelled_runs.pop(task_id, None)

    def rerun(self, task_id):
        if not self.can_rerun(task_id):
            return
        intent, input_identity = self._cancelled_runs[task_id]
        if self.dialog is not None:
            self.dialog.finish_input_edit()
        target = self.target()
        if self.dialog is None or not self.dialog.binding_valid or not self._matches_target(intent, target):
            self._status("工件或网格版本已变化，请重新选择与当前工件匹配的场景。")
            return
        draft = self._current_state(target[3]).draft
        if self._input_identity(draft) != input_identity:
            self._status("输入已变化，请重新选择与当前工件匹配的场景后计算。")
            return
        if self._run is not None:
            self._status("当前贴面任务仍在进行。")
            return
        self._submit_command(DEFECT_PROJECT_ACTION, intent.to_payload())

    def _sync_projection_target(self) -> None:
        target = self.target()
        if target == self._active_target:
            return
        if self.dialog is not None:
            self.dialog.finish_input_edit()
        self._stop_projection_request()
        previous, self._active_target = self._active_target, target
        if self.dialog is not None:
            self.dialog.set_active(False)
            if target is None or previous is None or previous[3] != target[3]:
                self.dialog.hide()
        self._viewport.clear_projection()
        self.dialog = self._dialogs.get(target[3]) if target else None
        if self.dialog is not None:
            self.dialog.set_target(target)
            self.dialog.set_active(True)
        self._present_state()

    def _set_layer_state(self, message: str) -> None:
        self.layer_state = message
        if not self.state.layers:
            self._layers.set_empty_message(message)

    def _present_status(self, message):
        if self.dialog is not None:
            self.dialog.set_status(message)
        self._set_layer_state(message)

    def _present_state(self, *, input_status=None, announce=False):
        target = self._active_target
        dialog = self.dialog
        self.result = None
        if target is None or dialog is None or not dialog.has_scene:
            self._viewport.clear_projection()
            self._layers.set_defect_annotations()
            self._present_status("当前未选择工件，也未载入缺陷场景。" if target is None else
                                 f"已选择工件：{target[1]}。尚未载入缺陷场景。")
            if dialog is not None:
                dialog.set_previous_draft_available(False)
            return
        current = self._current_state(target[3])
        draft, result = current.draft, current.result
        dialog.set_previous_draft_available(dialog.binding_valid and target[3] in self._previous_drafts)
        if (dialog.binding_valid and draft is not None and draft.input_signature is not None
                and current.result_signature == draft.input_signature and result is not None
                and result.project_id == self.state.project_id and result.ui_generation == self.state.generation
                and (result.block, result.mesh_revision, result.workpiece_frame_id) == (target[0], target[2], target[3])):
            self.result = result
            self._render_projection(result, announce=announce)
            return
        self._viewport.clear_projection()
        dialog.set_projection_coordinates(None)
        self._populate_defect_layers(None, stale=not dialog.binding_valid)
        self._present_status((input_status or _RESTORED) if dialog.binding_valid else _STALE)

    def _restore_state(self, block, frame, snapshot) -> bool:
        entity = self.state.entities.get(f"live:{block}")
        dialog = self._dialogs.get(frame)
        if entity is None or entity.get("workpiece_frame_id") != frame or dialog is None:
            return False
        active = self._active_target is not None and self._active_target[3] == frame
        if active:
            self._stop_projection_request()
        self._states[frame] = snapshot
        dialog.set_target(entity.get("projection_target"))
        dialog.restore_draft(snapshot.draft)
        if active:
            self._present_state(announce=True)
        return True

    def _record_state(self, target, label, before, after, *, token=None):
        block, _, _, frame, _ = target
        self._undo_session.record_value(
            label, before, after, lambda snapshot: self._restore_state(block, frame, snapshot),
            token=token, dependencies=self._dependencies(target),
        )

    def _on_defect_scene_loaded(self, scene: dict) -> None:
        target = self._active_target
        if self.dialog is None or target is None:
            return
        self._stop_projection_request()
        frame = target[3]
        before = self._current_state(frame)
        if before.draft is not None and scene_mesh_revision(before.draft.scene) != target[2]:
            self._previous_drafts[frame] = before.draft
        draft = self.dialog.capture_draft()
        after = before if draft == before.draft else ProjectionState(draft)
        self._states[frame] = after
        self._submit_command(DEFECT_IMPORT_ACTION, {"scene": scene})
        self._present_state(input_status=f"缺陷场景已载入（{len(scene['annotations'])} 个标注），尚未完成贴面计算。")
        self._record_state(target, "载入缺陷场景", before, after)

    def _apply_previous_draft(self):
        if self._active_target is not None and self.dialog is not None:
            draft = self._previous_drafts.get(self._active_target[3])
            if draft is not None:
                self.dialog.apply_draft_edits(draft)

    def discard_scene_for_model(self, frame_id) -> None:
        if frame_id is None:
            return
        if self._active_target is not None and self._active_target[3] == frame_id:
            self._stop_projection_request()
            self._finish_input_edit()
            self._active_target = None
            self.dialog = None
            self._present_state()
        dialog = self._dialogs.pop(frame_id, None)
        self._states.pop(frame_id, None)
        self._previous_drafts.pop(frame_id, None)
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
            dialog = DefectProjectionDialog(self._window)
            dialog.set_target(self._active_target)
            self._dialogs[self._active_target[3]] = dialog
            self.dialog = dialog
            dialog.scene_loaded.connect(lambda scene: self._on_defect_scene_loaded(scene) if self.dialog is dialog else None)
            dialog.inputs_changed.connect(lambda: self._projection_inputs_changed() if self.dialog is dialog else None)
            dialog.input_edit_started.connect(lambda: self._begin_input_edit() if self.dialog is dialog else None)
            dialog.input_edit_finished.connect(lambda: self._finish_input_edit() if self.dialog is dialog else None)
            dialog.projection_requested.connect(lambda scene: self._submit_projection(scene) if self.dialog is dialog else None)
            dialog.apply_previous_draft_requested.connect(self._apply_previous_draft)
            dialog.history_requested.connect(self._window._move_workbench_history)
        self.dialog.show()
        self.dialog.raise_()
        self.dialog.activateWindow()
        if action == DEFECT_IMPORT_ACTION:
            self.dialog.choose_scene()

    def _submit_projection(self, scene: dict) -> None:
        target = self.target()
        if self.dialog is not None and self.dialog.binding_valid and target is not None and self._run is None:
            self.dialog.finish_input_edit()
            intent = ProjectionIntent(target[0], target[2], target[3], scene)
            self._submit_command(DEFECT_PROJECT_ACTION, intent.to_payload())

    def _begin_input_edit(self):
        target = self._active_target
        if target is not None and self._edit is None:
            token = self._undo_session.history.reserve("编辑缺陷标注与相机", self._dependencies(target))
            self._edit = target, self._current_state(target[3]), token
            self._changed()

    def _finish_input_edit(self):
        edit, self._edit = self._edit, None
        if edit is None:
            return
        target, before, token = edit
        frame = target[3]
        after = self._current_state(frame)
        if after.draft == before.draft:
            self._states[frame] = after = before
            self._present_state()
        self._record_state(target, "编辑缺陷标注与相机", before, after, token=token)

    def _projection_inputs_changed(self) -> None:
        if self.dialog is None or not self.dialog.has_scene or self._active_target is None:
            return
        target = self._active_target
        frame = target[3]
        before = self._current_state(frame)
        draft = self.dialog.capture_draft()
        if draft == before.draft:
            return
        self._stop_projection_request()
        after = ProjectionState(draft)
        self._states[frame] = after
        self._present_state(input_status="标注或相机已更改，贴面结果已失效。请重新计算。")
        if self._edit is None:
            self._record_state(target, "编辑缺陷标注与相机", before, after)

    def _on_projection_timeout(self) -> None:
        self._invalidate_projection("未收到完整的贴面结果，请重新计算。")

    def reject(self, request_id, status):
        if request_id != self.request:
            return
        self._invalidate_projection(status, cancel=False)

    def _invalidate_projection(self, status=None, *, cancel=True) -> None:
        self._stop_projection_request(cancel=cancel)
        self._present_state()
        if status:
            self._present_status(status)

    def _stop_projection_request(self, *, cancel=True) -> None:
        run, self._run = self._run, None
        self._projection_timeout.stop()
        if run is None:
            return
        self._drop_pending(run.request_id)
        payload = self._projection_use_case.cancel_payload(run.request_id)
        self._undo_session.history.complete(run.token, effective=False)
        if self.dialog is not None:
            self.dialog.set_busy(False)
        if cancel and not run.succeeded and payload is not None:
            self._superseded_runs[run.request_id] = run.intent, self._input_identity(run.before.draft)
            if len(self._superseded_runs) > 256:
                self._superseded_runs.pop(next(iter(self._superseded_runs)))
            self._submit_command(TASK_CANCEL_ACTION, payload)
        self._changed()

    def close_projection(self) -> None:
        self._stop_projection_request()
        for dialog in self._dialogs.values():
            dialog.set_active(False)
            dialog.close()
            dialog.deleteLater()
        self._dialogs.clear()
        self._states.clear()
        self._previous_drafts.clear()
        self._superseded_runs.clear()
        self._cancelled_runs.clear()
        self.dialog = self.result = self._active_target = None

    def _show_projection(self, message: SurfaceProjectionUpdated) -> None:
        run = self._run
        if (self.state.mode != "normal" or self.dialog is None or run is None
                or message.request_id != run.request_id
                or message.project_id != self.state.project_id or message.ui_generation != self.state.generation
                or not self._matches_target(run.intent, self.target())):
            return
        if self._projection_use_case.accept_result(message).status != "accepted":
            return
        run.output = message
        self._finish_projection(run)

    def _finish_projection(self, run):
        if not run.succeeded or run.output is None:
            return
        target = self._active_target
        if self.dialog is None or not self.dialog.binding_valid or not self._matches_target(run.intent, target):
            self._stop_projection_request(cancel=False)
            return
        self._projection_timeout.stop()
        self._run = None
        self._drop_pending(run.request_id)
        self.dialog.set_busy(False)
        after = replace(run.before, result=run.output, result_signature=run.signature)
        self._states[target[3]] = after
        self._present_state(announce=True)
        prior = run.before.result
        same_result = (prior is not None and run.before.result_signature == run.signature
                       and prior.result == run.output.result)
        self._record_state(target, "计算缺陷贴面", run.before, run.before if same_result else after, token=run.token)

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

    def _populate_defect_layers(self, result, *, stale=False):
        entries = []
        if result is None:
            labels = self.dialog.annotation_labels() if self.dialog is not None else ()
            label = "草稿 · 待载入匹配场景" if stale else "待计算"
            for annotation in labels:
                entries.append({"id": annotation["id"], "kind": annotation["kind"],
                                "status": label,
                                "reason": "重新计算后更新" if not stale and annotation["kind"] == "point" else ""})
            self._layers.set_defect_annotations(label, label, entries)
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

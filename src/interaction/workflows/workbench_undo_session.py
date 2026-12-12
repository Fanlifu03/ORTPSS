"""Apply the workbench timeline and reconcile versioned pose operations."""
from dataclasses import dataclass
from itertools import count
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import QTimer

from core.contracts.ui_messages import (
    POSE_PLAYBACK_ACTION, POSE_RECEIPT_ACK, POSE_RECEIPT_QUERY, POSE_SESSION_CLOSE,
    POSE_UNDO_ACTION, RESOURCE_RELEASE_ACTION,
)
from .workbench_history import WorkbenchHistory
from .workbench_model_history import PendingModel, WorkbenchModelHistory


@dataclass
class PendingPose:
    number: int
    target: tuple
    record_token: int | None
    move_id: int | None
    direction: str | None = None
    rejected: bool = False
    unanswered: int = 0


@dataclass
class PendingImport:
    token: int
    selection_revision: int
    camera_revision: int


class WorkbenchUndoSession:
    def __init__(self, controller, submit, status, changed):
        self._controller = controller
        self._submit = submit
        self._status = status
        self._changed = changed
        self.history = WorkbenchHistory()
        self.models = WorkbenchModelHistory(self, controller)
        self._session = uuid4().hex
        self._numbers = count(1)
        self._requests = {}
        self._poses = {}
        self._controls = {}
        self._acks = {}
        self._opened = False
        self._active_move = None
        self._selection_revision = 0
        self._camera_revision = 0
        self._camera_gesture = None
        self._imports_by_block = {}
        self._timer = QTimer(controller)
        self._timer.setInterval(1500)
        self._timer.timeout.connect(self._query_pending)

    @staticmethod
    def _pose_dependency(target):
        return ("pose", target[0], target[3])

    def prepare_import(self, path):
        name = Path(path).name if isinstance(path, str) else "STL"
        return PendingImport(self.history.reserve(f"导入 {name}"),
                             self._selection_revision, self._camera_revision)

    def prepare_model(self, action, payload, target=None, batch=None):
        number = next(self._numbers)
        payload.update(history_session=self._session, operation_number=number)
        if target is not None:
            payload.setdefault("expected_version", target[2])
            payload.setdefault("workpiece_frame_id", target[3])
        return self.models.prepare(number, action, payload, target, batch)

    def prepare_pose(self, action, payload, target, move_id):
        number = next(self._numbers)
        block, name, version, frame, _path = target
        payload.update(history_session=self._session, operation_number=number,
                       expected_version=version, workpiece_frame_id=frame)
        token = None
        if action != POSE_PLAYBACK_ACTION:
            labels = {"model.transform": "移动", POSE_UNDO_ACTION: "菜单撤销位姿"}
            label = f'{labels.get(action, "菜单重做位姿")} {name}'
            token = self.history.reserve(label, (self._pose_dependency(target), ("workpiece", block, frame)))
        return PendingPose(number, target, token, move_id, payload.get("direction"))

    def track(self, request_id, tracked):
        self._requests[request_id] = tracked
        if isinstance(tracked, PendingModel):
            self.models.mark(tracked)
        if isinstance(tracked, (PendingPose, PendingModel)):
            self._opened = True
            self._poses[tracked.number] = request_id
            if not self._timer.isActive():
                self._timer.start()

    def reject(self, request_id, *, confirmed=False):
        item = self._requests.get(request_id)
        if isinstance(item, (PendingPose, PendingModel)):
            item.rejected = confirmed
            self._query(item.number)
        elif item is not None:
            self._requests.pop(request_id, None)
            self.history.complete(item.token, effective=False)
            self._changed()

    def handle_task(self, event):
        item = self._requests.get(event.request_id)
        block = event.diagnostics.get("block")
        if isinstance(item, PendingImport) and block and event.status == "queued":
            self._imports_by_block[block] = item
        if isinstance(item, PendingModel):
            self.models.observe(item, event)
        if event.status not in {"succeeded", "failed", "cancelled"}:
            return
        if isinstance(item, (PendingPose, PendingModel)):
            if isinstance(receipt := event.diagnostics.get("pose_receipt"), dict):
                self._finish_pose(item.number, receipt)
            return
        if item is not None:
            self._requests.pop(event.request_id, None)
            if event.status != "succeeded" and self._imports_by_block.get(block) is item:
                self._imports_by_block.pop(block)
            self.history.complete(item.token, effective=event.status == "succeeded",
                                  barrier_reason="导入撤销将在模型恢复阶段接入")
            self._changed()

    def handle_release_reply(self, reply):
        item = self._requests.get(reply.request_id)
        if not isinstance(item, PendingModel) or item.kind != "release":
            return False
        if isinstance(receipt := reply.payload.get("pose_receipt"), dict):
            self._finish_pose(item.number, receipt)
        elif reply.status != "accepted":
            self.reject(reply.request_id, confirmed=reply.status == "rejected")
        return True

    def _control_payload(self, number):
        return {"history_session": self._session, "operation_number": number}

    def _query(self, number):
        if number in self._poses:
            item = self._requests[self._poses[number]]
            item.unanswered += 1
            if item.unanswered >= 20:
                self._abandon_pose(number)
                return
            if item.unanswered == 1 and not item.rejected:
                self._status("操作结果待核实，正在查询服务回执")
            self._send_control(POSE_RECEIPT_QUERY, number)

    def _drop_control(self, action, number):
        request = self._controls.pop((action, number), None)
        if request is not None:
            self._controller._pending.pop(request, None)

    def _send_control(self, action, number):
        self._drop_control(action, number)
        request = self._submit(action, self._control_payload(number))
        if request in self._controller._pending:
            self._controls[(action, number)] = request

    def _query_pending(self):
        for number in tuple(self._poses):
            self._query(number)
        for number in tuple(self._acks):
            self._ack(number)

    def _ack(self, number):
        self._acks[number] = self._acks.get(number, 0) + 1
        self._send_control(POSE_RECEIPT_ACK, number)
        if self._acks.get(number, 0) >= 20:
            self._acks.pop(number)
            self._drop_control(POSE_RECEIPT_ACK, number)
            self._stop_when_idle()

    def _stop_when_idle(self):
        if not self._poses and not self._acks:
            self._timer.stop()

    def handle_control_reply(self, command, reply):
        action = command.action_id
        if action == POSE_SESSION_CLOSE:
            return
        number = command.payload["operation_number"]
        self._controls.pop((action, number), None)
        status = reply.payload.get("pose_receipt_status")
        if action == POSE_RECEIPT_ACK:
            if status == "retired":
                self._acks.pop(number, None)
                self._stop_when_idle()
            return
        if number not in self._poses:
            return
        receipt = reply.payload.get("pose_receipt")
        item = self._requests[self._poses[number]]
        if isinstance(receipt, dict):
            self._finish_pose(number, receipt, recovered=True)
        elif status == "pending":
            item.unanswered = 0
        elif status == "not_received" or (status == "unknown" and item.rejected):
            self._finish_pose(number, {"committed": False, "reason": "服务未受理该历史操作"}, acknowledge=False)
        elif status in ("unknown", "closed", "retired"):
            self._abandon_pose(number)

    def _abandon_pose(self, number):
        item = self._requests[self._poses[number]]
        if isinstance(item, PendingModel):
            self._finish_pose(number, {"committed": False, "unknown": True,
                                       "reason": "模型操作结果未知"}, acknowledge=False)
            self._controller._refresh_workbench_resources()
            return
        self.history.invalidate_dependency(self._pose_dependency(item.target), "位姿操作结果未知")
        self._finish_pose(number, {"committed": False, "reason": "位姿操作结果未知"}, acknowledge=False)
        self._controller._refresh_workbench_resources()
        self._status("位姿操作结果未知，相关位姿历史已失效")

    def _finish_pose(self, number, receipt, *, recovered=False, acknowledge=True):
        request_id = self._poses.pop(number, None)
        item = self._requests.pop(request_id, None)
        if item is None:
            return
        self._drop_control(POSE_RECEIPT_QUERY, number)
        if isinstance(item, PendingModel):
            block = receipt.get("block") or item.block
            if item.kind == "release":
                self._controller._pending.pop(request_id, None)
            if recovered and block:
                self._controller._reconcile_pose_task(request_id, block, receipt)
            self.models.finish(item, receipt)
            if acknowledge:
                self._ack(number)
            self._stop_when_idle()
            self._changed()
            return
        if recovered:
            self._controller._reconcile_pose_task(request_id, item.target[0], receipt)
        committed = receipt.get("committed") is True
        evicted = receipt.get("evicted_operation_id")
        if evicted and self.history.invalidate_dependency(("pose_operation", evicted), "位姿历史容量已达上限"):
            self._status("位姿历史容量已达上限，已清理最早的一步")
        if item.move_id is not None:
            self.history.resolve_move(item.move_id, committed=committed)
            action = "撤销" if item.direction == "undo" else "重做"
            message = f"已{action}模型位姿" if committed else f"模型位姿{action}失败 · {receipt.get('reason') or '操作未提交'}"
            self._status(message)
        elif committed and receipt.get("effect") and receipt.get("reversible") and receipt.get("pose_operation_id"):
            operation_id = receipt["pose_operation_id"]
            self.history.complete(
                item.record_token, effective=True,
                undo=lambda: self._restore_pose(item.target, operation_id, "undo"),
                redo=lambda: self._restore_pose(item.target, operation_id, "redo"),
                dependencies=(self._pose_dependency(item.target), ("workpiece", item.target[0], item.target[3]),
                              ("pose_operation", operation_id)),
            )
        else:
            self.history.complete(item.record_token, effective=False)
            if committed and receipt.get("effect"):
                self.history.invalidate_dependency(self._pose_dependency(item.target), "位姿已更新")
                self._status("位姿已更新，本次无法撤销")
        if acknowledge:
            self._ack(number)
        self._stop_when_idle()
        self._changed()

    def _restore_pose(self, target, operation_id, direction):
        block, _name, _version, frame, _path = target
        current = self._controller.state.entities.get(f"live:{block}", {}).get("projection_target")
        if current is None or current[3] != frame:
            self.invalidate_workpiece(block, frame)
            self._status("工件已变化，位姿历史已失效")
            return False
        if self._controller._block_has_active_task(block):
            self._status("工件正在使用，请等待任务结束")
            return False
        move = self._active_move
        request = self._submit(
            POSE_PLAYBACK_ACTION, {"block": block, "pose_operation_id": operation_id, "direction": direction},
            history_move_id=move.move_id,
        )
        return False if request is None else None

    def move(self, direction):
        move = self.history.begin_move(direction)
        if move is None:
            self._status(self.history.reason(direction) or "当前无法执行该历史操作")
            return
        self._active_move = move
        try:
            applied = getattr(move.target, direction)()
        except Exception as error:
            self.history.resolve_move(move.move_id, committed=False)
            self._status(f"工作台历史操作未完成 · {error}")
        else:
            if applied is not None:
                self.history.resolve_move(move.move_id, committed=applied)
        finally:
            self._active_move = None
            self._changed()

    def invalidate_workpiece(self, block, frame):
        removed = self.history.invalidate_dependency(("workpiece", block, frame), "工件已移除或替换")
        if removed:
            self._status(f"工件已移除或替换，{removed} 步历史已失效")
            self._changed()

    def record_value(self, label, before, after, apply, *, token=None, dependencies=(), before_ref=None):
        if token is None and before == after:
            return
        if token is None:
            token = self.history.reserve(label, dependencies)
        saved = before_ref if before_ref is not None else [before]
        self.history.complete(token, effective=before != after,
                              undo=lambda: apply(saved[0]), redo=lambda: apply(after))
        self._changed()

    def selection_changed(self):
        self._selection_revision += 1

    def import_presentation(self, block):
        intent = self._imports_by_block.pop(block, None)
        select = intent is None or intent.selection_revision == self._selection_revision
        fit = self._camera_gesture is None and (intent is None or intent.camera_revision == self._camera_revision)
        return select, fit

    def begin_camera(self, label, viewport):
        if self._camera_gesture is not None:
            return
        before = viewport.camera_state()
        if before is not None:
            self._camera_gesture = (self.history.reserve(label), before)
            self._changed()

    def end_camera(self, viewport, *, cancelled=False):
        gesture, self._camera_gesture = self._camera_gesture, None
        if gesture is None:
            return
        token, before = gesture
        after = viewport.camera_state()
        if cancelled or after is None:
            self.history.complete(token, effective=False)
            self._changed()
        else:
            self.record_camera(viewport, before, after, token=token)

    def record_camera(self, viewport, before, after, *, label=None, token=None):
        if after != before:
            self._camera_revision += 1

        def apply(state):
            restored = viewport.restore_camera_state(state)
            if restored:
                self._camera_revision += 1
            return restored

        if before != after and self.models.replay is not None:
            token = token if token is not None else self.history.reserve(label)
            before_ref = [before]
            self.models.camera_write(token, before_ref, after)
            self.record_value(label, before, after, apply, token=token, before_ref=before_ref)
        else:
            self.record_value(label, before, after, apply, token=token)

    def close(self):
        self._timer.stop()
        gesture, self._camera_gesture = self._camera_gesture, None
        if gesture is not None:
            self.history.complete(gesture[0], effective=False)
        self._imports_by_block.clear()
        if self._opened:
            self._opened = False
            self._submit(POSE_SESSION_CLOSE, {"history_session": self._session})

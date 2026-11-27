"""Restore workbench model content through the versioned history service."""
from dataclasses import dataclass, field
from core.contracts.model_messages import ModelDisplayNotice
from pathlib import Path

from PySide6.QtWidgets import QMessageBox

from core.contracts.ui_messages import POSE_PLAYBACK_ACTION, RESOURCE_RELEASE_ACTION


@dataclass
class ModelChange:
    handle: str
    block: str
    before_frame: str | None
    after_frame: str | None

    @property
    def dependencies(self):
        return tuple(("workpiece", self.block, frame)
                     for frame in (self.before_frame, self.after_frame) if frame)


@dataclass
class ModelBatch:
    token: int
    label: str
    remaining: int
    before_selection: tuple | None
    before_camera: tuple | None
    selection_revision: int
    camera_revision: int
    changes: dict[int, ModelChange] = field(default_factory=dict)
    after_selection: tuple | None = None
    after_camera: tuple | None = None
    owns_selection: bool = False
    owns_camera: bool = False


@dataclass
class ModelReplay:
    batch: ModelBatch
    move_id: int
    direction: str
    remaining: list[ModelChange]
    selection_at_start: tuple | None
    camera_at_start: tuple | None
    selection_revision: int
    camera_revision: int
    applied: list[ModelChange] = field(default_factory=list)
    compensating: bool = False
    selection_write: tuple | None = None
    camera_write: tuple | None = None
    source_states: set[str] = field(default_factory=set)

    @property
    def send_direction(self):
        if self.compensating:
            return "redo" if self.direction == "undo" else "undo"
        return self.direction

    @property
    def selection_target(self):
        return self.batch.before_selection if self.direction == "undo" else self.batch.after_selection

    @property
    def camera_target(self):
        return self.batch.before_camera if self.direction == "undo" else self.batch.after_camera


@dataclass
class PendingModel:
    number: int
    kind: str
    payload: dict
    target: tuple | None = None
    batch: ModelBatch | None = None
    change: ModelChange | None = None
    rejected: bool = False
    unanswered: int = 0
    block: str | None = None

    @property
    def selection_revision(self):
        return self.batch.selection_revision

    @property
    def camera_revision(self):
        return self.batch.camera_revision


class WorkbenchModelHistory:
    """Own model batches, presentation state and compensation on the GUI thread."""

    def __init__(self, owner, controller):
        self.owner = owner
        self.controller = controller
        self.retained = {}
        self.presentations = {}
        self._deferred_selection = None
        self.replay = None
        self._in_flight = {}

    @property
    def _viewport(self):
        return self.controller._viewport.viewport

    def batch(self, label, count):
        return ModelBatch(
            self.owner.history.reserve(label), label, count, self.controller._selection_identity(),
            self._viewport.camera_state(), self.owner._selection_revision, self.owner._camera_revision,
        )

    def prepare(self, number, action, payload, target, batch=None):
        if action == "import.workpiece":
            name = Path(payload["path"]).name
            batch = batch or self.batch(f"导入 {name}", 1)
            return PendingModel(number, "import", dict(payload), batch=batch)
        if action == RESOURCE_RELEASE_ACTION:
            return PendingModel(number, "release", dict(payload), target, block=payload.get("block"))
        if payload["pose_operation_id"] == "model:remove":
            batch = self.batch(f"移除 {target[1]}", 1)
            return PendingModel(number, "remove", dict(payload), target, batch, block=target[0])
        replay = self.replay
        change = replay.remaining[0] if replay and replay.remaining else None
        return PendingModel(number, "play", dict(payload), target, change=change, block=payload.get("block"))

    def observe(self, item, event):
        block = event.diagnostics.get("block")
        if block and event.status == "queued":
            item.block = block
            self.mark(item)
            if item.kind == "import":
                self.owner._imports_by_block[block] = item

    def mark(self, item):
        if item.block:
            self._in_flight.setdefault(item.block, set()).add(item.number)

    def preserves_frame(self, block):
        return bool(self._in_flight.get(block))

    def _unmark(self, item):
        numbers = self._in_flight.get(item.block)
        if numbers is not None:
            numbers.discard(item.number)
            if not numbers:
                self._in_flight.pop(item.block, None)

    def finish(self, item, receipt):
        self._unmark(item)
        if item.kind == "release":
            if receipt.get("committed"):
                for frame in receipt.get("removed_frames", ()):
                    self.retained.pop((item.block, frame), None)
                self.controller._accept_model_release(item.block, receipt)
            elif receipt.get("unknown") and item.target is not None:
                self.owner.invalidate_workpiece(item.block, item.target[3])
                self.owner._status("资源释放结果未知，等待资源核对")
            elif receipt.get("reason"):
                self.owner._status(receipt["reason"])
            return
        if item.kind == "play":
            self._finish_item(item, receipt)
            return
        if receipt.get("committed"):
            before, after = receipt.get("before_frame"), receipt.get("after_frame")
            self._apply_presence(receipt)
            if receipt.get("reversible") and receipt.get("pose_operation_id"):
                item.batch.changes[item.number] = ModelChange(receipt["pose_operation_id"], receipt["block"],
                                                              before, after)
            else:
                affected = receipt.get("invalidated_frames") or ([before] if before else [])
                self.controller._discard_saved_frames(receipt["block"], affected)
                self.owner.history.barrier(item.batch.label, "该模型内容未保留，历史到此为止")
        elif receipt.get("reason_code") == "model_retention_limit" and item.kind == "import":
            self._offer_unretained_import(item, receipt)
        elif receipt.get("unknown"):
            frame = item.target[3] if item.target is not None else None
            if item.block:
                self.owner.invalidate_workpiece(item.block, frame)
            self.owner.history.barrier(item.batch.label, "模型操作结果未知，等待资源核对")
        elif receipt.get("reason"):
            self.owner._status(receipt["reason"])
        if not receipt.get("committed") and self.owner._imports_by_block.get(item.block) is item:
            self.owner._imports_by_block.pop(item.block, None)
        self._finish_batch(item.batch)

    def _offer_unretained_import(self, item, receipt):
        details = receipt.get("details", receipt)
        frame = details.get("workpiece_frame_id") or details.get("before_frame")
        version = details.get("expected_version")
        if frame is None or version is None:
            self.owner._status("模型恢复空间不足，导入已取消。可在资源监控释放保留项")
            return
        path = item.payload["path"]
        name = Path(path).name
        count = details.get("affected_history_items", "相关")
        answer = QMessageBox.question(
            self.controller._window, "模型恢复空间不足",
            f"继续覆盖「{name}」将失去当前网格、位姿菜单及该模型 {count} 条内容恢复记录。\n"
            f"需要 {details.get('needed_bytes', '更多')} 字节保留空间。取消可保留当前模型及历史。\n"
            "确认放弃这些恢复记录并继续覆盖？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if answer == QMessageBox.StandardButton.Yes:
            item.batch.remaining += 1
            request = self.owner._submit("import.workpiece", {
                "path": path, "allow_loss": True, "expected_version": version, "workpiece_frame_id": frame,
                "expected_source_sha256": details.get("source_sha256"),
            }, model_batch=item.batch)
            if request is None:
                item.batch.remaining -= 1
        else:
            self.owner._status(f"已取消覆盖 {name}，保留当前模型和历史")

    def _finish_batch(self, batch):
        batch.remaining -= 1
        if batch.remaining:
            return
        changes = tuple(batch.changes[key] for key in sorted(batch.changes))
        if not changes:
            self.owner.history.complete(batch.token, effective=False)
            return
        batch.owns_selection = batch.selection_revision == self.owner._selection_revision
        batch.owns_camera = batch.camera_revision == self.owner._camera_revision
        if batch.owns_selection and len(changes) > 1 and changes[-1].after_frame is not None:
            last = changes[-1]
            self.controller._restore_selection((f"live:{last.block}", last.after_frame))
        batch.after_selection = self.controller._selection_identity()
        batch.after_camera = self._viewport.camera_state()
        dependencies = tuple(dependency for change in changes for dependency in change.dependencies)
        label = batch.label if batch.label.startswith(("导入 ", "移除 ")) else f"导入 {len(changes)} 个 STL"
        self.owner.history.complete(
            batch.token, effective=True, label=label, dependencies=dependencies,
            undo=lambda: self._start_replay(batch, changes, "undo"),
            redo=lambda: self._start_replay(batch, changes, "redo"),
        )

    def capture(self, block, *, retained_frame=None):
        if retained_frame is not None:
            return self.retained.get((block, retained_frame))
        entity = self.controller.state.entities.get(f"live:{block}")
        return entity.get("projection_target") if entity else None

    def playback_capture(self, change, direction):
        frame, retained = ((change.after_frame, change.before_frame) if direction == "undo"
                           else (change.before_frame, change.after_frame))
        active = self.capture(change.block)
        if frame is None:
            return self.capture(change.block, retained_frame=retained) if active is None else None
        return active if active is not None and active[3] == frame else None

    def has_retained(self, block):
        return any(name == block for name, _frame in self.retained)

    def _start_replay(self, batch, changes, direction):
        ordered = list(reversed(changes)) if direction == "undo" else list(changes)
        for change in ordered:
            if (self.playback_capture(change, direction) is None
                    or self.controller._block_has_active_task(change.block)):
                self.owner._status("模型内容或任务状态已变化，无法恢复该操作")
                return False
        self.replay = ModelReplay(
            batch, self.owner._active_move.move_id, direction, ordered, self.controller._selection_identity(),
            self._viewport.camera_state(), self.owner._selection_revision, self.owner._camera_revision,
        )
        if not self._send_item():
            self.replay = None
            return False
        return None

    def _send_item(self):
        replay = self.replay
        change = replay.remaining[0]
        if self.playback_capture(change, replay.send_direction) is None:
            return False
        return self.owner._submit(POSE_PLAYBACK_ACTION, {
            "block": change.block, "pose_operation_id": change.handle, "direction": replay.send_direction,
        }, history_move_id=replay.move_id) is not None

    def _finish_item(self, item, receipt):
        replay = self.replay
        if replay is None or not replay.remaining or item.change is not replay.remaining[0]:
            return
        if receipt.get("committed"):
            self._apply_presence(receipt, defer_selection=True)
            if receipt.get("source_state"):
                replay.source_states.add(receipt["source_state"])
            replay.applied.append(replay.remaining.pop(0))
            if not replay.remaining:
                self._settle(not replay.compensating)
                return
            if self._send_item():
                return
        if replay.compensating or receipt.get("unknown"):
            self._freeze_replay(replay)
        elif replay.applied:
            replay.remaining = list(reversed(replay.applied))
            replay.applied.clear()
            replay.compensating = True
            if not self._send_item():
                self._freeze_replay(replay)
        else:
            self._settle(False, reason=receipt.get("reason"))

    def _apply_presence(self, receipt, *, defer_selection=False):
        block = receipt["block"]
        if receipt.get("present") is False:
            existing = self.capture(block)
            name = existing[1] if existing else block
            path = existing[4] if existing else None
            frame = receipt["workpiece_frame_id"]
            self.retained[(block, frame)] = (block, name, receipt["version"], frame, path)
            self.controller._detach_model_presentation(block, receipt["version"], defer_selection=defer_selection)
        else:
            self.retained.pop((block, receipt.get("workpiece_frame_id")), None)
            if receipt.get("present") is True:
                live = self.capture(block)
                if live is None or (live[2], live[3]) != (receipt["version"], receipt["workpiece_frame_id"]):
                    self.presentations[(block, receipt["workpiece_frame_id"])] = receipt["version"]
                if "display" in receipt:
                    self.controller._window._model_display.accept(ModelDisplayNotice.from_data(receipt["display"]))

    def _freeze_replay(self, replay):
        for change in (*replay.remaining, *replay.applied):
            for dependency in change.dependencies:
                self.owner.history.invalidate_dependency(dependency, "模型恢复需对账")
        self.controller._refresh_workbench_resources()
        self._settle(False, reason="模型批次部分提交或结果未知，已保留现场并刷新资源状态")

    def _settle(self, committed, *, reason=None):
        replay, self.replay = self.replay, None
        if committed:
            self._settle_selection(replay)
            self._settle_camera(replay)
        elif replay.compensating and reason is None:
            if replay.selection_revision == self.owner._selection_revision:
                self.controller._restore_selection(replay.selection_at_start)
            else:
                self._rebase_write(replay.selection_write, replay.selection_at_start,
                                   self.controller._selection_dependencies)
            if replay.camera_at_start is not None and replay.camera_revision == self.owner._camera_revision:
                self._viewport.restore_camera_state(replay.camera_at_start)
            reason = "批次未完成，已补偿确认提交的子项，原模型状态已恢复"
        self.owner.history.resolve_move(replay.move_id, committed=committed)
        if committed and replay.source_states:
            labels = {"changed": "源 STL 已变化", "missing": "源 STL 已缺失"}
            reason = "已使用保留内容恢复模型历史 · " + "、".join(labels[state] for state in sorted(replay.source_states))
        self.owner._status(reason or ("已使用保留内容恢复模型历史" if committed else "模型历史操作未提交，已保留原状态"))

    def selection_write(self, token, before_ref, after):
        replay = self.replay
        if replay is not None and replay.selection_write is None:
            replay.selection_write = token, before_ref, after

    def camera_write(self, token, before_ref, after):
        replay = self.replay
        if replay is not None and replay.camera_write is None:
            replay.camera_write = token, before_ref, after

    def _rebase_write(self, entry, value, dependencies=None):
        if entry is None:
            return
        token, before_ref, after = entry
        before_ref[0] = value
        move = self.owner.history._move
        if move is None:
            return
        for record in move.later:
            if record.sequence == token:
                if value == after:
                    move.later.remove(record)
                elif dependencies is not None:
                    record.dependencies = frozenset(dependencies(value, after))
                break

    def _settle_selection(self, replay):
        if not replay.batch.owns_selection:
            return
        selection = replay.selection_target
        if replay.selection_revision == self.owner._selection_revision:
            if not self.controller._restore_selection(selection) and selection is not None:
                self._deferred_selection = selection, replay.selection_revision
        else:
            self._rebase_write(replay.selection_write, selection, self.controller._selection_dependencies)

    def model_presented(self, identity):
        pending = self._deferred_selection
        if pending is not None and identity == pending[0]:
            self._deferred_selection = None
            if self.owner._selection_revision == pending[1]:
                self.controller._restore_selection(identity)

    def _settle_camera(self, replay):
        state = replay.camera_target
        if not replay.batch.owns_camera or state is None:
            return
        if replay.camera_revision == self.owner._camera_revision:
            self._viewport.restore_camera_state(state)
        else:
            self._rebase_write(replay.camera_write, state)

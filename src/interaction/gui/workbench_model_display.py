"""Present committed model revisions through the workbench display protocol."""

from dataclasses import asdict, dataclass, replace
from time import monotonic

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QPushButton

from core.contracts.model_messages import (
    MODEL_DISPLAY_CONTROL, MODEL_DISPLAY_PROTOCOL, ModelDisplayNotice, ModelUpdated,
)
from core.contracts.ui_messages import CommandReply


@dataclass
class _Presentation:
    notice: ModelDisplayNotice
    geometry: ModelUpdated | None = None
    installed: bool = False
    waiting_for_frame: bool = False
    attempts: int = 0
    next_attempt: float = 0
    rendered_cells: int = 0
    fit_camera: bool = False
    camera_revision: int = 0
    select_on_display: bool = False
    selection_revision: int = 0


class WorkbenchModelDisplay:
    def __init__(self, window, controller, viewport):
        self._window = window
        self._controller = controller
        self._viewport = viewport
        self._session = controller._undo_session._session
        self._models: dict[str, _Presentation] = {}
        self._withdrawn: dict[str, tuple[int, int]] = {}
        self._terminal: dict[str, dict] = {}
        self._negotiation_sent = False
        self._closed = False
        self._timer = QTimer(window)
        self._timer.setInterval(150)
        self._timer.timeout.connect(self._tick)
        self._retry = QPushButton("重试模型显示", window)
        self._retry.clicked.connect(lambda _checked: self.retry())
        window.statusBar().addPermanentWidget(self._retry)
        self._retry.hide()

    def start(self):
        if (not self._negotiation_sent and self._controller.state.mode == "normal"
                and self._controller._model_history_enabled and self._viewport.plotter is not None):
            self._negotiation_sent = True
            self._viewport.set_model_frame_callback(self.frame_finished)
            self._send("negotiate", protocol=MODEL_DISPLAY_PROTOCOL)

    def _send(self, action, **data):
        return self._controller.send_model_display({"session": self._session, "operation": action, **data})

    @staticmethod
    def _key(identity):
        return identity.generation, identity.version

    @staticmethod
    def _target(notice):
        return {"identity": asdict(notice.identity), "reservation_id": notice.reservation_id}

    def handle_reply(self, reply):
        if not isinstance(reply, CommandReply) or reply.action_id != MODEL_DISPLAY_CONTROL:
            return False
        if self._closed or reply.status != "succeeded" or reply.source != "live":
            return True
        payload = reply.payload
        action = payload.get("operation")
        if action == "negotiate" and payload.get("protocol") == MODEL_DISPLAY_PROTOCOL:
            self._timer.start()
            self._send("query")
        elif action in {"query", "retry"}:
            for data in payload.get("notices", ()):
                self.accept(ModelDisplayNotice.from_data(data))
            if data := payload.get("notice"):
                self.accept(ModelDisplayNotice.from_data(data))
        elif action in {"complete", "stop"} and payload.get("settled"):
            self._terminal.pop(payload.get("reservation_id"), None)
        elif action == "claim" and not payload.get("current"):
            data = payload.get("identity", {})
            current = self._models.get(data.get("block"))
            if (current is not None and current.notice.state == "pending"
                    and self._target(current.notice) == {"identity": data, "reservation_id": payload.get("reservation_id")}):
                self._stop(current, "模型显示已变更，等待当前版本")
                self._send("query")
        return True

    def accept(self, notice):
        identity = notice.identity
        block = identity.block
        if (self._closed or identity.session != self._session
                or self._key(identity) <= self._withdrawn.get(block, (-1, -1))):
            return
        current = self._models.get(block)
        if current is not None:
            existing = current.notice
            if existing.identity != identity and self._key(identity) <= self._key(existing.identity):
                return
            if existing.identity == identity:
                if existing.reservation_id == notice.reservation_id:
                    if existing.state != "pending" and notice.state == "pending":
                        return
                    if existing.state == "displayed":
                        return
                    current.notice = notice
                    self._report_status(current)
                    return
                if existing.reservation_id and (not notice.reservation_id or
                        int(notice.reservation_id.rsplit(":", 1)[1]) < int(existing.reservation_id.rsplit(":", 1)[1])):
                    return
            if existing.state == "pending":
                self._stop(current, "显示已被新发布代替")
        changed_publication = current is None or current.notice.identity != identity
        presentation = _Presentation(notice)
        self._models[block] = presentation
        if changed_publication:
            self._viewport.withdraw_model_presentation(block, self._viewport.model_presentation_identity(block))
            self._window._pending_model_draws.pop(block, None)
            self._window._model_draw_retries.pop(block, None)
            self._window._model_versions[block] = identity.version
            self._controller.record_live_model(notice.source, block)
            self._controller.record_projection_target(block, notice.source, identity.version, identity.frame,
                                                      notice.source_path)
            if not notice.restoring_pose:
                undo = self._controller._undo_session
                presentation.select_on_display, presentation.fit_camera = undo.import_presentation(block)
                presentation.camera_revision = undo._camera_revision
                presentation.selection_revision = undo._selection_revision
            elif self._controller.state.selected_id == f"live:{block}":
                self._window._set_selection(notice.source, block)
        elif current is not None:
            presentation.fit_camera = current.fit_camera
            presentation.camera_revision = current.camera_revision
            presentation.select_on_display = current.select_on_display
            presentation.selection_revision = current.selection_revision
        self._report_status(presentation)
        if notice.state == "pending":
            self._advance(presentation, monotonic())

    def _report_status(self, presentation):
        notice = presentation.notice
        entity = self._controller.state.entities.get(f"live:{notice.identity.block}")
        if entity is not None:
            if notice.state == "displayed":
                entity.pop("display_status", None)
            else:
                entity["display_status"] = notice.reason or "模型已提交，等待显示"
            if self._controller.state.selected_id == entity["entity_id"]:
                self._controller._properties.set_entity(entity)
        if notice.state == "paused" and notice.reason:
            self._window.statusBar().showMessage(notice.reason, 5000)
        self._retry.setVisible(any(p.notice.state == "paused" for p in self._models.values()))

    def _visible(self, block):
        entity = self._controller.state.entities.get(f"live:{block}", {})
        return self._window.isVisible() and entity.get("visible", True)

    def receive_geometry(self, result):
        identity = result.display_identity
        current = self._models.get(result.block)
        if (current is not None and current.notice.identity == identity and current.notice.state == "pending"
                and current.notice.reservation_id == result.reservation_id and not current.installed
                and current.geometry is None):
            current.geometry = result
            current.next_attempt = 0
            self._advance(current, monotonic())

    def supersedes_legacy(self, block, version):
        current = self._models.get(block)
        return current is not None and version <= current.notice.identity.version

    def _advance(self, presentation, now):
        notice = presentation.notice
        block = notice.identity.block
        if notice.state != "pending" or presentation.next_attempt > now:
            return
        if not self._visible(block):
            reason = "模型已隐藏，显示已暂停" if self._window.isVisible() else "窗口已隐藏，显示已暂停"
            self._stop(presentation, reason, select_committed=True)
            return
        if presentation.attempts > self._window._model_draw_retry_limit:
            self._stop(presentation, "模型已提交，显示失败，可重试显示", select_committed=True)
            return
        if presentation.installed:
            if not presentation.waiting_for_frame:
                presentation.waiting_for_frame = True
                self._viewport.render()
        elif presentation.geometry is None:
            presentation.next_attempt = now + 0.6
            self._send("claim", **self._target(notice))
        else:
            self._install(presentation)

    def _install(self, presentation):
        notice = presentation.notice
        block = notice.identity.block
        undo = self._controller._undo_session
        fit = (presentation.fit_camera and presentation.camera_revision == undo._camera_revision
               and undo._camera_gesture is None)
        try:
            presentation.waiting_for_frame = True
            presentation.rendered_cells = self._window._install_model_geometry(presentation.geometry, fit=fit)
            presentation.installed = True
            presentation.geometry = None
            if not self._select_import(presentation) and self._controller.state.selected_id == f"live:{block}":
                self._window._set_selection(notice.source, block)
            self._viewport.render()
        except Exception as exc:
            self._viewport.withdraw_model_presentation(block, notice.identity)
            presentation.waiting_for_frame = False
            presentation.installed = False
            presentation.attempts += 1
            presentation.next_attempt = monotonic() + 0.15
            self._window._log_exception("渲染成果失败", exc)
            self._window.statusBar().showMessage(f"渲染成果失败: {exc}", 5000)

    def _select_import(self, presentation):
        if not presentation.select_on_display:
            return False
        presentation.select_on_display = False
        if presentation.selection_revision != self._controller._undo_session._selection_revision:
            return False
        notice = presentation.notice
        self._window._set_selection(notice.source, notice.identity.block)
        return True

    def frame_finished(self, frame_number, members, succeeded):
        for identity, reservation in members:
            if identity is None or reservation is None:
                continue
            current = self._models.get(identity.block)
            if (current is None or current.notice.identity != identity or current.notice.state != "pending"
                    or current.notice.reservation_id != reservation or not current.installed):
                continue
            if not self._visible(identity.block):
                self._stop(current, "模型已隐藏，显示已暂停")
            elif succeeded:
                self._report_terminal(current.notice, "complete", frame_number=frame_number)
                current.notice = replace(current.notice, state="displayed")
                self._viewport.finish_model_presentation(identity, reservation)
                self._report_status(current)
                models = self._controller._undo_session.models
                models.presentations.pop((identity.block, identity.frame), None)
                models.model_presented((f"live:{identity.block}", identity.frame))
                self._window._log_model_ready(identity.block, identity.version, current.rendered_cells,
                                              reservation_id=reservation, frame_number=frame_number)
            elif current.waiting_for_frame:
                current.waiting_for_frame = False
                current.attempts += 1
                current.next_attempt = monotonic() + 0.15

    def _report_terminal(self, notice, action, **details):
        if notice.reservation_id is None or notice.reservation_id in self._terminal:
            return
        report = {"operation": action, **self._target(notice), **details}
        self._terminal[notice.reservation_id] = report
        self._controller.send_model_display({"session": self._session, **report})

    def _stop(self, current, reason, *, select_committed=False):
        notice = current.notice
        self._viewport.withdraw_model_presentation(notice.identity.block, notice.identity)
        current.geometry = None
        current.installed = current.waiting_for_frame = False
        current.notice = replace(notice, state="paused", reason=reason)
        if select_committed:
            self._select_import(current)
        self._report_terminal(notice, "stop", reason=reason)
        self._report_status(current)

    def _tick(self):
        now = monotonic()
        for report in tuple(self._terminal.values()):
            self._controller.send_model_display({"session": self._session, **report})
        for current in tuple(self._models.values()):
            self._advance(current, now)

    def retry(self, *, block=None):
        if block is None:
            selected = self._controller.state.entities.get(self._controller.state.selected_id, {})
            block = selected.get("block")
            if block not in self._models or self._models[block].notice.state != "paused":
                block = next((name for name, model in self._models.items() if model.notice.state == "paused"), None)
        current = self._models.get(block)
        if current is not None and current.notice.state == "paused" and self._visible(block):
            self._send("retry", **self._target(current.notice))

    def visibility_changed(self, block, visible):
        current = self._models.get(block)
        if current is not None:
            if not visible and current.notice.state == "pending":
                self._stop(current, "模型已隐藏，显示已暂停")
            elif visible and current.notice.state == "paused":
                self.retry(block=block)

    def window_hidden(self):
        for current in tuple(self._models.values()):
            if current.notice.state == "pending":
                self._stop(current, "窗口已隐藏，显示已暂停")

    def window_shown(self):
        for block, current in tuple(self._models.items()):
            if current.notice.state == "paused" and (current.notice.reason or "").startswith("窗口已隐藏"):
                self.retry(block=block)

    def discard(self, block, *, version=None):
        current = self._models.get(block)
        if current is not None:
            identity = current.notice.identity
            if version is not None and version < identity.version:
                return
            if current.notice.state == "pending":
                self._stop(current, "模型已移出")
            self._models.pop(block)
            self._viewport.withdraw_model_presentation(block, identity)
            self._withdrawn[block] = identity.generation, identity.version if version is None else version
            self._report_status(current)

    def close(self):
        if self._closed:
            return
        self._closed = True
        self._timer.stop()
        self.window_hidden()
        self._models.clear()
        if self._negotiation_sent:
            self._send("disconnect")

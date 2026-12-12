"""Ordered thickness workflows and their workbench history/viewport integration."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from weakref import ref

import numpy as np
from PySide6.QtCore import QSignalBlocker
from PySide6.QtWidgets import QDialog

from core.contracts.thickness_messages import THICKNESS_ACTIONS, THICKNESS_GENERATE, THICKNESS_IMPORT, ThicknessResult
from core.contracts.ui_messages import CommandReply, TASK_CANCEL_ACTION, TaskEvent
from core.contracts.workpiece_geometry import geometry_for, move_points

from .thickness_panel import GenerateThicknessDialog, ImportThicknessDialog
from .thickness_viewport import ThicknessViewport


_ANCHOR_STATUS = {
    "anchored": "实测 · 已贴面",
    "off_surface": "离面超限",
    "ambiguous_surface": "薄壁或折返表面归属不明",
    "invalid_coordinate": "坐标无效",
}


@dataclass(frozen=True)
class _Group:
    measurement: object
    field: object = None
    raw_visible: bool = True
    field_visible: bool = True

    @property
    def target(self):
        return self.measurement.preview.target

    @property
    def anchors(self):
        return self.field.anchors if self.field is not None else self.measurement.anchors


@dataclass(frozen=True)
class _Pending:
    operation: str
    target: tuple
    token: int | None


class _Rows(Sequence):
    def __init__(self, group, bound):
        self.group = group
        self.rows = group.measurement.preview.batch.rows
        self.batch = group.measurement.preview.batch
        self.bound = bound

    def __len__(self):
        return len(self.rows)

    def __getitem__(self, index):
        if isinstance(index, slice):
            return [self[i] for i in range(*index.indices(len(self)))]
        row = self.rows[index]
        anchors = self.group.anchors
        diagnosis = "未绑定" if not self.bound or anchors is None else _ANCHOR_STATUS.get(str(anchors.reason[index]), "未贴面")
        if row.issues:
            diagnosis = "，".join(row.issues)
        elif anchors is not None and np.isfinite(anchors.distance[index]):
            distance = anchors.distance[index] * self.group.measurement.preview.scale_mm
            diagnosis += f" · 贴合距离 {distance:.5g} mm"
        return {
            "line": f"{row.line} / {row.ordinal}", "provenance": self.batch.source,
            "x": row.raw_values[0], "y": row.raw_values[1], "z": row.raw_values[2],
            "reading": row.raw_values[3], "unit": self.batch.thickness_unit, "diagnostic": diagnosis,
        }


class WorkbenchThickness:
    def __init__(self, window, controller, viewport, panel, dock):
        self.window = window
        self.controller = controller
        self.viewport = viewport
        self.panel = panel
        self.dock = dock
        self.layers = ThicknessViewport(viewport, self._raw_clicked, self._face_clicked)
        self._groups = {}
        self._meshes = {}
        self._layer_keys = {}
        self._binding_checks = {}
        self._history_keys = set()
        self._pending = {}
        self._session = controller._undo_session._session
        self._list_key = ()
        self._panel_key = None
        self._selected = None
        self._import_dialog = None
        self._generate_dialog = None
        self._preview = None
        self._query = False
        self._suspended = None
        self._closed = False
        self._service_used = False
        panel.import_requested.connect(self.open_import)
        panel.generate_requested.connect(self.open_generate)
        panel.raw_visibility_changed.connect(lambda shown: self._visibility("raw_visible", shown))
        panel.field_visibility_changed.connect(lambda shown: self._visibility("field_visible", shown))
        panel.query_mode_changed.connect(self._query_changed)
        panel.target_changed.connect(self._target_selected)
        panel.table.cellClicked.connect(self._raw_table_clicked)
        dock.visibilityChanged.connect(self._dock_visibility)
        viewport.thickness_pick = self.layers.pick
        viewport.model_drag_changed.connect(self._drag_changed)

    @property
    def _history(self):
        return self.controller._undo_session.history

    def _target(self):
        row = self.controller.state.entities.get(self.controller.state.selected_id, {})
        return row.get("projection_target")

    def _target_for(self, block):
        entity = self.controller.state.entities.get(f"live:{block}", {})
        return entity.get("projection_target")

    @staticmethod
    def _key(target):
        return target[0], target[3]

    def _mesh(self, target):
        active = self._meshes.get(target[0])
        if active is None or active[:2] != (target[2], target[3]):
            return None
        return active[2]()

    def _group(self, target):
        return self._groups.get(self._key(target))

    def _shown_group(self, target):
        return self._group(target) or next((group for key, group in reversed(self._groups.items())
                                            if key[0] == target[0]), None)

    def _matching_geometry(self, target, group):
        if group is None or self._key(target) != (group.target.block, group.target.frame):
            return None
        mesh = self._mesh(target)
        reference = geometry_for(mesh)
        if (reference is None or not reference.trusted or reference.frame != group.target.frame
                or reference.topology != group.target.topology
                or (reference.scale_mm is not None and reference.scale_mm != group.measurement.preview.scale_mm)):
            return None
        block = target[0]
        key = target[2], id(mesh), id(group.measurement), id(group.field)
        if (check := self._binding_checks.get(block)) is not None and check[0] == key:
            return mesh if check[1] else None
        self._binding_checks[block] = key, False
        anchors = group.anchors
        if anchors is not None:
            attached = anchors.face_index >= 0
            ids = anchors.face_index[attached]
            if len(ids) and (ids.max() >= len(mesh.faces) or not np.array_equal(mesh.faces[ids], anchors.vertex_ids[attached])):
                return None
        surface = group.field
        if surface is not None and len(surface.source_faces):
            ids = surface.source_faces
            if ids.max() >= len(mesh.faces) or not np.array_equal(mesh.faces[ids], surface.source_vertex_ids):
                return None
        self._binding_checks[block] = key, True
        return mesh

    def sync(self):
        if self._closed:
            return
        target = self._target()
        target_key = (target[0], target[2], target[3]) if target else None
        block = target[0] if target else None
        if self._selected != target_key:
            previous = self._selected
            self._selected = target_key
            if previous is not None:
                self._abandon_pending(operations={"preview", "confirm", "inspect"})
                self._clear_preview()
                if self._import_dialog is not None:
                    self._set_import_target(target)
                    self._import_dialog.set_preview_error("目标工件已变更，请重新预览。")
                if self._generate_dialog is not None:
                    self._generate_dialog.reject()
                    self._generate_dialog = None
            self.panel.set_readout(None)
        self._abandon_pending(operations={"generate"}, invalid_target_only=True)
        entries = tuple((item["block"], item["name"]) for item in self.controller.state.entities.values()
                        if item.get("projection_target") is not None)
        if entries != self._list_key or self.panel.target.currentData() != block:
            self._list_key = entries
            with QSignalBlocker(self.panel.target):
                self.panel.set_targets([{"id": name, "label": label} for name, label in entries])
                self.panel.target.setCurrentIndex(self.panel.target.findData(block) if block else -1)
        shown = self._shown_group(target) if target else None
        exact = self._group(target) if target else None
        mesh = self._matching_geometry(target, exact) if exact is not None else None
        self._refresh_layers()
        self.layers.set_legend_target(block)
        self.layers.set_query_target(block if mesh is not None and self._query and self._suspended != block else None)
        available = self.controller._capabilities
        can_import = bool(target and available.get(THICKNESS_IMPORT) and available[THICKNESS_IMPORT].available)
        can_generate = bool(mesh is not None and available.get(THICKNESS_GENERATE) and available[THICKNESS_GENERATE].available)
        busy = bool(block and self.controller._block_has_active_task(block)) or bool(self._pending)
        self.panel.set_availability(can_import and not busy, can_generate and not busy)
        self.window._action_registry.actions[THICKNESS_IMPORT].setEnabled(can_import and not busy)
        self.window._action_registry.actions[THICKNESS_GENERATE].setEnabled(can_generate and not busy)
        panel_key = (target_key, id(shown), mesh is not None)
        if panel_key != self._panel_key:
            self._panel_key = panel_key
            self.panel.set_raw_points(_Rows(shown, mesh is not None) if shown is not None else ())
            self.panel.set_layer_state(shown.raw_visible if shown else True, shown.field_visible if shown else True,
                                       self._query)
            message = "请选择工件" if target is None else "未载入厚度数据"
            tooltip = ""
            if shown is not None:
                batch = shown.measurement.preview.batch
                uncertainty = shown.measurement.preview.uncertainty
                message = f"原始测点 {len(batch.rows)} 条 · 坐标 {batch.coordinate_unit} · 膜厚 {batch.thickness_unit}"
                if mesh is None:
                    message += " · 未绑定，需重新确认原始 STL 坐标"
                elif shown.field is not None:
                    message += f" · 云图 {len(shown.field.field.faces)} 个曲面单元"
                    tooltip = "\n".join(shown.field.field.diagnostics)
                uncertainty_note = f"{uncertainty[0]:g} {uncertainty[1]}（{uncertainty[2]}）" if uncertainty else "未提供"
                tooltip = "\n".join(filter(None, (f"SHA-256 {batch.digest}", f"测量不确定性 {uncertainty_note}", tooltip)))
            self.panel.set_target_status(block or "", message)
            self.panel.status.setToolTip(tooltip)

    def geometry_ready(self, result):
        if self._suspended == result.block:
            self._suspended = None
        self._meshes[result.block] = (result.version, result.workpiece_frame_id, ref(result.mesh))
        self.sync()

    def remove(self, block, *, retain=False):
        self._meshes.pop(block, None)
        self._layer_keys.pop(block, None)
        self._binding_checks.pop(block, None)
        self.layers.remove(block)
        if not retain:
            for key in tuple(self._history_keys | self._groups.keys()):
                if key[0] == block:
                    self.forget(*key)
        self.sync()

    def forget(self, block, frame):
        self._groups.pop((block, frame), None)
        self._history_keys.discard((block, frame))
        self._history.invalidate_dependency(("thickness", block, frame), "膜厚工件已释放")
        self.sync()

    def _refresh_layers(self):
        for block in tuple(self._layer_keys):
            if self._target_for(block) is None:
                self._layer_keys.pop(block, None)
                self.layers.remove(block)
        for row in self.controller.state.entities.values():
            target = row.get("projection_target")
            if target is None:
                continue
            block = target[0]
            group = self._group(target)
            stored = self._layer_keys.get(block)
            key = (target[2], id(group.measurement) if group else None, id(group.field) if group else None)
            mesh = self._matching_geometry(target, group) if group is not None and key != stored else None
            if key != stored:
                self.layers.remove(block)
                self._layer_keys.pop(block, None)
                if mesh is not None:
                    try:
                        self._install_layers(block, group, mesh)
                    except Exception as error:
                        self._status(f"膜厚图层显示失败 · {error}")
                        self.layers.remove(block)
                    else:
                        self._layer_keys[block] = key
            if block in self._layer_keys:
                shown = row.get("visible", True) and self._suspended != block
                self.layers.set_visibility(block, shown and group.raw_visible, shown and group.field_visible)

    def _install_layers(self, block, group, mesh):
        anchors = group.anchors
        raw_xyz = raw_ids = vertices = faces = values = None
        if anchors is not None:
            raw_ids = np.flatnonzero((anchors.face_index >= 0) & np.asarray([
                row.thickness_um is not None and not row.issues for row in group.measurement.preview.batch.rows
            ]))
            raw_xyz = np.einsum("ij,ijk->ik", anchors.barycentric[raw_ids], mesh.vertices[anchors.vertex_ids[raw_ids]])
        if group.field is not None:
            field = group.field.field
            faces, values = field.faces, field.values_um
            vertex_faces = np.empty(len(field.vertices_mm), dtype=np.int64)
            vertex_faces[faces.ravel()] = np.repeat(field.source_face, 3)
            vertices = np.einsum("ij,ijk->ik", field.source_barycentric, mesh.vertices[mesh.faces[vertex_faces]])
        self.layers.set_layers(block, raw_xyz=raw_xyz, raw_indices=raw_ids, field_vertices=vertices,
                               field_triangles=faces, field_values=values, raw_visible=group.raw_visible,
                               field_visible=group.field_visible)
        self.viewport.render()

    def _status(self, message):
        self.window.statusBar().showMessage(message, 6000)

    def _command(self, action, payload):
        gateway = self.controller._gateway
        if gateway is None:
            return None
        state = self.controller.state
        return gateway.create(action, project_id=state.project_id, ui_generation=state.generation,
                              mode=state.mode, payload=payload)

    def _control(self, operation):
        if self._service_used:
            command = self._command(THICKNESS_IMPORT, {"operation": operation, "session": self._session})
            if command is not None:
                self.controller._gateway.send(command)

    def _request(self, operation, signature):
        target = self._target()
        if target is None or self._pending or self.controller._block_has_active_task(target[0]):
            self._status("请选择空闲的有效工件。")
            return
        block, _, revision, frame, _ = target
        payload = {**signature, "operation": operation, "session": self._session, "block": block,
                   "workpiece_frame_id": frame, "mesh_revision": revision}
        command = self._command(THICKNESS_GENERATE if operation in {"generate", "inspect"} else THICKNESS_IMPORT,
                                payload)
        if command is None:
            return
        token = None
        if operation in {"confirm", "generate"}:
            label = "生成膜厚云图" if operation == "generate" else "导入厚度数据"
            token = self._history.reserve(label, (("workpiece", block, frame), ("thickness", block, frame)))
            self._history_keys.add((block, frame))
        self._pending[command.request_id] = _Pending(operation, target, token)
        self._service_used = True
        if not self.controller._gateway.send(command) and command.request_id in self._pending:
            self._failed(command.request_id, "膜厚请求无法提交。")
        self.sync()
        return command.request_id in self._pending

    def _clear_preview(self):
        if self._preview is not None:
            self._preview = None
            self._control("discard")

    def _invalidate_preview(self):
        self._abandon_pending(operations={"preview"})
        self._preview = None
        self._control("discard")

    def _abandon_pending(self, *, operations=None, invalid_target_only=False):
        for request, pending in tuple(self._pending.items()):
            if operations is not None and pending.operation not in operations:
                continue
            if invalid_target_only and self._target_for(pending.target[0]) == pending.target:
                continue
            self._pending.pop(request, None)
            if pending.token is not None:
                self._history.complete(pending.token, effective=False)
            if command := self._command(TASK_CANCEL_ACTION, {"task_id": request}):
                self.controller._gateway.send(command)
            if invalid_target_only:
                self._status("膜厚生成已取消，原工件已释放或版本已变更。")

    def open_import(self):
        if self._target() is None or not self.panel.import_button.isEnabled():
            return
        self.dock.show()
        self.dock.raise_()
        if self._generate_dialog is not None:
            self._generate_dialog.reject()
        if self._import_dialog is None:
            dialog = self._import_dialog = ImportThicknessDialog(self.window)
            self._set_import_target(self._target())
            dialog.preview_requested.connect(self._preview_requested)
            dialog.confirm_requested.connect(self._confirm)
            dialog.preview_invalidated.connect(self._invalidate_preview)
            dialog.finished.connect(self._close_import)
        self._import_dialog.show()
        self._import_dialog.raise_()

    def _set_import_target(self, target):
        dialog = self._import_dialog
        reference = geometry_for(self._mesh(target)) if target is not None else None
        scale = reference.scale_mm if reference is not None else None
        dialog.target_label.setText(f"工件 {target[1]}" if target is not None else "请选择工件")
        with QSignalBlocker(dialog.scale):
            dialog.scale.setValue(scale if scale is not None else 1.)
            dialog.scale.setEnabled(scale is None)

    def _preview_requested(self, payload):
        self._clear_preview()
        self._request("preview", payload)

    def _confirm(self, token):
        if self._preview is not None and self._preview.token == token:
            self._request("confirm", {"token": token})

    def _close_import(self, result):
        if result != QDialog.DialogCode.Accepted:
            self._abandon_pending(operations={"preview", "confirm"})
            self._preview = None
            self._control("discard")
        if self._import_dialog is not None:
            self._import_dialog.deleteLater()
            self._import_dialog = None

    def open_generate(self):
        target = self._target()
        if target is None or not self.panel.generate_button.isEnabled():
            return
        self.dock.show()
        self.dock.raise_()
        if self._import_dialog is not None:
            self._import_dialog.reject()
        if self._generate_dialog is not None:
            self._generate_dialog.raise_()
            return
        group = self._group(target)
        dialog = self._generate_dialog = GenerateThicknessDialog(self.window)
        if group.field is not None:
            d, s, tolerance = group.field.settings
            dialog.d.setValue(d)
            dialog.s.setValue(s)
            dialog.tolerance.setValue(tolerance)
        dialog.generate_requested.connect(lambda settings: self._generate(settings, dialog))
        dialog.inspection_requested.connect(lambda settings: self._inspect(settings, dialog))
        dialog.parameters_changed.connect(lambda: self._abandon_pending(operations={"inspect"}))
        dialog.finished.connect(lambda _: self._close_generate(dialog))
        dialog.show()
        dialog.raise_()

    def _generate(self, settings, dialog):
        target = self._target()
        group = self._group(target) if target is not None else None
        if group is None or dialog is not self._generate_dialog:
            return
        params = tuple(settings[name] for name in ("d_mm", "s_mm", "position_tolerance_mm"))
        if group.field is not None and group.field.settings == params:
            self._status("该测量与参数已生成云图。")
            dialog.accept()
        elif self._request("generate", {**settings, "measurement": group.measurement.token}):
            dialog.accept()

    def _inspect(self, settings, dialog):
        target = self._target()
        group = self._group(target) if target is not None else None
        if group is not None and dialog is self._generate_dialog:
            if self._request("inspect", {**settings, "measurement": group.measurement.token}):
                dialog.set_inspection(("正在识别扫线…",), busy=True)

    def _close_generate(self, dialog):
        if self._generate_dialog is dialog:
            self._generate_dialog = None
            self._abandon_pending(operations={"inspect"})
        dialog.deleteLater()

    def _failed(self, request, message):
        pending = self._pending.pop(request, None)
        if pending is None:
            return
        if pending.token is not None:
            self._history.complete(pending.token, effective=False)
        if self._import_dialog is not None and pending.operation in {"confirm", "preview"}:
            self._import_dialog.set_preview_error(message)
        if self._generate_dialog is not None and pending.operation == "inspect":
            self._generate_dialog.set_inspection((message,))
        self._status(message)
        self.sync()

    def handle_result(self, result):
        if self._suspended is not None and isinstance(result, CommandReply):
            if result.action_id == "model.transform" and result.status == "rejected":
                self.viewport.restore_committed_transform(self._suspended)
                self._drag_changed(False)
        if self._suspended is not None and isinstance(result, TaskEvent):
            if (result.status in {"failed", "cancelled"} and result.diagnostics.get("block") == self._suspended
                    and result.diagnostics.get("action_id") == "model.transform"):
                self._drag_changed(False)
        if isinstance(result, CommandReply) and result.action_id in THICKNESS_ACTIONS:
            if result.status == "rejected":
                self._failed(result.request_id, result.message)
            return True
        if isinstance(result, TaskEvent) and result.request_id in self._pending:
            if result.status in {"failed", "cancelled"}:
                self._failed(result.request_id, result.diagnostics.get("message") or "膜厚操作已取消。")
            return False
        if not isinstance(result, ThicknessResult):
            return False
        pending = self._pending.pop(result.request_id, None)
        if pending is None:
            return True
        # A submitted generation stays with its originating workpiece when the panel changes selection.
        target = self._target_for(pending.target[0]) if pending.operation == "generate" else self._target()
        published = result.target
        if (self._closed or target is None or pending.target != target or pending.operation != result.operation
                or published.session != self._session
                or (published.block, published.revision, published.frame) != (target[0], target[2], target[3])):
            if pending.token is not None:
                self._history.complete(pending.token, effective=False)
            if pending.operation == "generate" and not self._closed:
                self._status("膜厚结果已失效，未更新云图。")
            self.sync()
            return True
        if result.operation == "preview":
            if self._import_dialog is not None:
                self._preview = result.value
                self._import_dialog.set_preview(result.value.summary)
            else:
                self._control("discard")
        elif result.operation == "inspect":
            if self._generate_dialog is not None:
                self._generate_dialog.set_inspection(result.value)
        else:
            key = self._key(target)
            previous = self._groups.get(key)
            if result.operation == "confirm":
                same = previous is not None and previous.measurement.token == result.value.token
                value = _Group(result.value)
            else:
                same = previous is None or previous.measurement.token != result.value.measurement.token
                value = replace(previous, field=result.value) if previous is not None else None
            self._complete(pending.token, key, previous, value, effective=not same)
            if result.operation == "confirm" and self._import_dialog is not None:
                self._preview = None
                self._import_dialog.accept()
        self.sync()
        return True

    def _complete(self, token, key, previous, current, *, effective=True):
        if token not in self._history.pending:
            return
        if effective:
            self._apply(key, current)
        self._history.complete(token, effective=effective,
                               undo=lambda: self._apply(key, previous), redo=lambda: self._apply(key, current))
        self.controller.availability_changed.emit()

    def _apply(self, key, value):
        if value is None:
            self._groups.pop(key, None)
        else:
            self._groups[key] = value
        self.sync()
        return True

    def _visibility(self, layer, shown):
        target = self._target()
        group = self._group(target) if target else None
        if group is None or getattr(group, layer) == shown:
            self._panel_key = None
            self.sync()
            return
        key = self._key(target)
        label = "实测点" if layer == "raw_visible" else "膜厚云图"
        token = self._history.reserve(f"{'显示' if shown else '隐藏'}{label}",
                                      (("workpiece", *key), ("thickness", *key)))
        self._complete(token, key, group, replace(group, **{layer: shown}))

    def _target_selected(self, block):
        if block and (row := self.controller.state.entities.get(f"live:{block}")):
            self.controller.select_user_model(row["name"], block)

    def _query_changed(self, enabled):
        self._query = enabled
        self.sync()

    def _dock_visibility(self, visible):
        if not visible and self._query:
            self._query = False
            self._panel_key = None
            self.sync()

    def _drag_changed(self, active):
        self._suspended = self.window._current_block if active else None
        self.sync()

    def _raw_table_clicked(self, row, _column):
        target = self._target()
        if target is not None:
            row += (self.panel.page.value() - 1) * self.panel.page_size.value()
            self._raw_clicked(target[0], row, allow_unbound=True)

    def _raw_clicked(self, block, row, *, allow_unbound=False):
        target = self._target_for(block)
        group = self._shown_group(target) if allow_unbound and target else self._group(target) if target else None
        if group is None:
            return
        batch = group.measurement.preview.batch
        if not 0 <= row < len(batch.rows):
            return
        entry = batch.rows[row]
        return self.panel.set_readout({"kind": "实测", "value": entry.thickness, "unit": batch.thickness_unit,
                                      "message": f"文件行 {entry.line} · 采集序号 {entry.ordinal}"})

    def _face_clicked(self, block, face, position):
        target = self._target_for(block)
        group = self._group(target) if target else None
        mesh = self._matching_geometry(target, group) if group is not None else None
        if mesh is None or group.field is None or not group.field_visible:
            self.panel.set_readout({"kind": "缺测"})
            return
        reference = geometry_for(mesh)
        mapping = np.asarray(group.field.reference_pose) @ np.linalg.inv(np.asarray(reference.pose))
        sample = group.field.field.sample(move_points(position, mapping), face_index=face)
        labels = {"interpolated": "插值", "ambiguous_coverage": "缺测·扫线覆盖歧义", "uncovered": "缺测"}
        provenance = "文件行 " + "、".join(map(str, sample.source_lines)) if sample.source_lines else ""
        if sample.coverage_sources:
            provenance = "\n".join(map(str, sample.coverage_sources))
        return self.panel.set_readout({"kind": labels[sample.reason], "value": sample.value_um,
                                      "unit": "μm", "message": provenance})

    def close(self):
        if self._closed:
            return
        self._closed = True
        self._abandon_pending()
        self._control("close")
        if self._import_dialog is not None:
            self._import_dialog.reject()
        if self._generate_dialog is not None:
            self._generate_dialog.reject()
        for block in tuple(self._layer_keys):
            self.layers.remove(block)
        self._groups.clear()
        for key in self._history_keys:
            self._history.invalidate_dependency(("thickness", *key), "膜厚会话已关闭")
        self._history_keys.clear()
        self._meshes.clear()
        self._layer_keys.clear()


"""Edit original-image pixels and inspect the result of a surface projection."""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtCore import QEvent, QPointF, QSignalBlocker, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QComboBox, QDialog, QFileDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QPlainTextEdit, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from core.contracts.surface_projection import scene_distortion_coefficients, scene_mesh_revision, validate_scene


SAMPLE_SCENE = Path(__file__).resolve().parents[3] / "tests" / "fixtures" / "surface_projection" / "scene.json"


def scene_signature(scene):
    """Return a stable signature for a validated projection input scene."""
    encoded = json.dumps(scene, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True)
class ProjectionDraft:
    scene: dict
    frame_id: str
    source_path: str
    mesh_path: str
    image: QPixmap = field(compare=False)
    image_key: int
    rows: tuple[tuple[str, ...], ...]
    intrinsics: str
    extrinsics: str
    distortion_model: str
    distortion_coefficients: str
    input_signature: str | None


class DefectProjectionDialog(QDialog):
    scene_loaded = Signal(dict)
    inputs_changed = Signal()
    projection_requested = Signal(dict)
    input_edit_started = Signal()
    input_edit_finished = Signal()
    history_requested = Signal(str)
    apply_previous_draft_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("缺陷点与轮廓线贴面")
        self.resize(1250, 700)
        self._scene = None
        self._target = None
        self._active = True
        self._image = QPixmap()
        self._editing = False
        self._busy = False
        self._sample_start = None
        self._source_path = None
        self._mesh_path = None
        self._draft_frame_id = None
        self._previous_draft_available = False
        self._edit_control = None
        self._edit_original = ""

        layout = QVBoxLayout(self)
        load = QPushButton("选择场景 JSON…")
        sample = QPushButton("合成平板样例")
        cylinder = QPushButton("合成圆柱样例")
        load.clicked.connect(self.choose_scene)
        sample.clicked.connect(lambda: self.load_scene(SAMPLE_SCENE))
        cylinder.clicked.connect(lambda: self.load_scene(SAMPLE_SCENE.with_name("cylinder_scene.json")))
        actions = QHBoxLayout()
        actions.addWidget(load)
        actions.addWidget(sample)
        actions.addWidget(cylinder)
        actions.addStretch()
        layout.addLayout(actions)

        self.workpiece = QLabel()
        self.scene_source = QLabel()
        self.scene_source.setTextFormat(Qt.TextFormat.PlainText)
        self.scene_source.hide()
        self.image = QLabel("载入场景后显示原图")
        self.image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image.setMinimumSize(380, 250)
        layout.addWidget(self.workpiece)
        layout.addWidget(self.scene_source)

        self.table = QTableWidget(0, 10)
        self.table.setHorizontalHeaderLabels(("标注 ID", "类型", "环 ID", "角色", "闭合", "u", "v", "X（mm）", "Y（mm）", "Z（mm）"))
        for column, width in enumerate((78, 95, 70, 52, 48, 62, 62, 82, 82, 82)):
            self.table.setColumnWidth(column, width)
        self.table.setAlternatingRowColors(True)
        self.table.cellChanged.connect(lambda *_: self._changed())
        self.table.currentCellChanged.connect(lambda *_: self._redraw())
        body = QHBoxLayout()
        body.addWidget(self.image, 1)
        body.addWidget(self.table, 2)
        layout.addLayout(body, 1)

        rows = QHBoxLayout()
        point = QPushButton("添加点")
        vertex = QPushButton("添加轮廓顶点")
        delete = QPushButton("移除选中行")
        apply_previous = QPushButton("应用上次草稿编辑")
        apply_previous.setEnabled(False)
        apply_previous.clicked.connect(self.apply_previous_draft_requested.emit)
        self._apply_previous_button = apply_previous
        point.clicked.connect(lambda: self._add_row("point"))
        vertex.clicked.connect(lambda: self._add_row("contour"))
        delete.clicked.connect(self._delete_row)
        for button in (point, vertex, delete, apply_previous):
            rows.addWidget(button)
        rows.addStretch()
        layout.addLayout(rows)

        self.intrinsics = QLineEdit()
        self.extrinsics = QLineEdit()
        self.distortion_model = QComboBox()
        self.distortion_model.addItem("无畸变 / 已校正", "none")
        self.distortion_model.addItem("Brown–Conrady", "brown_conrady")
        self.distortion_coefficients = QLineEdit()
        self.distortion_coefficients.setPlaceholderText("[k1, k2, p1, p2, k3]")
        self.distortion_coefficients.setToolTip("可选 OpenCV 系数，顺序为 k1, k2, p1, p2[, k3[, k4, k5, k6]]；支持 4、5 或 8 个数值。")
        self.distortion_model.currentIndexChanged.connect(self._distortion_model_changed)
        self.distortion_coefficients.setEnabled(False)
        self._field_text = {}
        for widget in (self.intrinsics, self.extrinsics, self.distortion_coefficients):
            self._field_text[widget] = widget.text()
            widget.textChanged.connect(lambda _text, control=widget: self._changed(control))
            widget.editingFinished.connect(self.finish_input_edit)
            widget.installEventFilter(self)
        form = QFormLayout()
        form.addRow("相机内参 · K", self.intrinsics)
        form.addRow("畸变模型", self.distortion_model)
        form.addRow("畸变系数", self.distortion_coefficients)
        label = QLabel("T_camera_from_workpiece · mm")
        label.setTextFormat(Qt.TextFormat.PlainText)
        form.addRow(label, self.extrinsics)
        layout.addLayout(form)
        layout.addWidget(QLabel("原图标注使用标定畸变参数，已校正图像选择无畸变。像素原点为左上像素中心，u 向右，v 向下；轮廓按表格行序连接。"))

        self.status = QLabel("请导入配套 STL，并载入与当前网格版本匹配的场景。")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.diagnostics = QPlainTextEdit(readOnly=True)
        self.diagnostics.setMaximumHeight(100)
        self.diagnostics.hide()
        layout.addWidget(self.diagnostics)
        self.project = QPushButton("计算贴面")
        self.project.clicked.connect(self.request_projection)
        layout.addWidget(self.project, alignment=Qt.AlignmentFlag.AlignRight)
        self.set_target(None)

    @property
    def target(self):
        return self._target

    def clear_scene(self):
        """Clear the loaded scene and all UI state derived from it."""
        self._editing = True
        self._clear_projection_rows()
        self._scene = None
        self._source_path = self._mesh_path = None
        self._draft_frame_id = None
        self._image = QPixmap()
        self.table.setRowCount(0)
        self.intrinsics.clear()
        self.extrinsics.clear()
        self.distortion_model.setCurrentIndex(self.distortion_model.findData("none"))
        self.distortion_coefficients.clear()
        self.distortion_coefficients.setEnabled(False)
        self.image.setPixmap(QPixmap())
        self.image.setText('载入场景后显示原图')
        self._editing = False
        self._show_scene_source()
        self.set_status("请导入配套 STL，并载入与当前网格版本匹配的场景。")
        self._sync_button()

    def set_active(self, active: bool):
        self._active = bool(active)
        self._sync_button()

    def set_target(self, target):
        """Target is (block, source, revision, frame_id, source_path)."""
        if self._target == target and target is not None:
            return
        self._target = target
        self.workpiece.setText(f"工件 {target[1]} · 版本 {target[2]} · workpiece / mm" if target else "未选择工件")
        if self.has_scene and not self.binding_valid:
            self.set_status("结果已失效。请为当前工件版本重新载入匹配场景。")
        self._sync_button()

    def set_busy(self, busy):
        self._busy = busy
        self._sync_button()

    def _sync_button(self):
        self.project.setEnabled(self._active and self.binding_valid and not self._busy)

    @property
    def binding_valid(self):
        target = self._target
        return bool(self._scene and target and target[4] and target[3] == self._draft_frame_id
                    and target[2] == scene_mesh_revision(self._scene) and Path(target[4]).resolve() == self._mesh_path)

    def _show_scene_source(self):
        path = self._source_path
        self.scene_source.setVisible(path is not None)
        self.scene_source.setToolTip(str(path) if path else "")
        if path is not None:
            revision = scene_mesh_revision(self._scene)
            self.scene_source.setText(f"场景 {path.name} · 网格版本 {revision}")

    def capture_draft(self):
        if self._scene is None or self._source_path is None:
            return None
        rows = self._input_rows()
        try:
            signature = scene_signature(self.scene_for_projection())
        except (TypeError, ValueError):
            signature = None
        return ProjectionDraft(deepcopy(self._scene), self._draft_frame_id,
                               str(self._source_path), str(self._mesh_path), QPixmap(self._image),
                               self._image.cacheKey(), rows,
                               self.intrinsics.text(), self.extrinsics.text(), str(self.distortion_model.currentData()),
                               self.distortion_coefficients.text(), signature)

    def restore_draft(self, draft):
        self._editing = True
        try:
            if draft is None:
                self.clear_scene()
                return
            self._scene = deepcopy(draft.scene)
            self._source_path, self._mesh_path = Path(draft.source_path), Path(draft.mesh_path) if draft.mesh_path else None
            self._image = QPixmap(draft.image)
            self._clear_projection_rows()
            self.table.setRowCount(0)
            for row in draft.rows:
                self._append(row)
            self.intrinsics.setText(draft.intrinsics)
            self.extrinsics.setText(draft.extrinsics)
            self.distortion_model.setCurrentIndex(self.distortion_model.findData(draft.distortion_model))
            self.distortion_coefficients.setText(draft.distortion_coefficients)
            self.distortion_coefficients.setEnabled(draft.distortion_model == "brown_conrady")
            self.image.setPixmap(self._image)
            self.image.setText("")
            self._draft_frame_id = draft.frame_id
            self._show_scene_source()
        finally:
            self._editing = False
        self._sync_button()
        self._redraw()

    def set_previous_draft_available(self, available):
        self._previous_draft_available = bool(available)
        self._apply_previous_button.setEnabled(self._previous_draft_available)

    def apply_draft_edits(self, draft):
        if not draft or self._scene is None or not self.binding_valid:
            return False
        candidate = deepcopy(self._scene)
        try:
            candidate["annotations"] = self._annotations_from_rows(draft.rows, self._image.width(), self._image.height())
            candidate["camera"]["K"] = json.loads(draft.intrinsics)
            candidate["camera"]["T_camera_from_workpiece"] = json.loads(draft.extrinsics)
            candidate["camera"]["distortion_model"] = draft.distortion_model
            candidate["camera"].pop("distortion", None)
            candidate["camera"]["distortion_coefficients"] = [] if draft.distortion_model == "none" else json.loads(draft.distortion_coefficients)
            validate_scene(candidate)
        except (TypeError, ValueError) as error:
            self.set_status(f"旧草稿应用失败 · {error}")
            return False
        self.finish_input_edit()
        self._editing = True
        try:
            self._clear_projection_rows()
            self.table.setRowCount(0)
            for row in draft.rows:
                self._append(row)
            self.intrinsics.setText(draft.intrinsics)
            self.extrinsics.setText(draft.extrinsics)
            self.distortion_model.setCurrentIndex(self.distortion_model.findData(draft.distortion_model))
            self.distortion_coefficients.setText(draft.distortion_coefficients)
            self.distortion_coefficients.setEnabled(draft.distortion_model == "brown_conrady")
        finally:
            self._editing = False
        self.inputs_changed.emit()
        self._redraw()
        return True

    def choose_scene(self):
        target = self._target
        filename, _ = QFileDialog.getOpenFileName(self, "选择缺陷场景", "", "场景 JSON (*.json)")
        if filename and self._active and self._target == target:
            self.load_scene(Path(filename))

    def load_scene(self, path):
        if not self._active:
            return False
        try:
            path = Path(path)
            scene = json.loads(path.read_text(encoding="utf-8-sig"))
            validate_scene(scene)
            image = scene["image"]
            pixmap = QPixmap(str(path.parent / image["uri"]))
            if pixmap.isNull() or (pixmap.width(), pixmap.height()) != (image["width"], image["height"]):
                raise ValueError("照片无法读取，或尺寸与场景声明不符。")
            mesh = scene.get("mesh", {})
            mesh_uri = mesh.get("uri")
            mesh_path = (path.parent / mesh_uri).resolve() if mesh_uri else None
            revision = scene_mesh_revision(scene)
            if mesh_path is None or revision is None:
                raise ValueError("场景必须指定关联的 STL 路径和网格版本。")
        except (OSError, KeyError, TypeError, ValueError) as error:
            self.set_status(f"载入失败 · {error}")
            return False

        # A real scene is usable only for the currently selected workpiece
        # revision. Keep the existing scene intact when this check fails.
        target = self._target
        if target is None:
            self.set_status("未选择工件。请先选择工件，再载入与其网格版本匹配的场景。")
            return False
        target_path = Path(target[4]).resolve() if target[4] else None
        if target_path != mesh_path:
            self.set_status("场景关联的 STL 路径与当前工件不匹配，请选择正确工件的场景。")
            return False
        if target[2] != revision:
            self.set_status(f"场景网格版本与当前工件不匹配（场景 {revision}，当前 {target[2]}），请载入当前版本场景。")
            return False

        self.finish_input_edit()
        self._scene, self._image = scene, pixmap
        self._source_path, self._mesh_path = path.resolve(), mesh_path
        self._draft_frame_id = target[3]
        self._show_scene_source()
        self._editing = True
        self._clear_projection_rows()
        self.table.setRowCount(0)
        for annotation in scene["annotations"]:
            aid, kind = annotation["id"], annotation["kind"]
            if kind == "point":
                self._append((aid, kind, "", "", "", *annotation["pixel"]))
                continue
            for ring in annotation["rings"]:
                closed = str(ring.get("closed", annotation.get("closed", False))).lower()
                for pixel in ring["pixels"]:
                    self._append((aid, kind, ring["id"], ring["role"], closed, *pixel))
        self.intrinsics.setText(json.dumps(scene["camera"]["K"]))
        self.extrinsics.setText(json.dumps(scene["camera"]["T_camera_from_workpiece"]))
        camera = scene["camera"]
        self.distortion_model.setCurrentIndex(self.distortion_model.findData(camera.get("distortion_model", "none")))
        coefficients = scene_distortion_coefficients(camera)
        self.distortion_coefficients.setText(json.dumps(list(coefficients)) if coefficients is not None else "[]")
        self.distortion_coefficients.setEnabled(self.distortion_model.currentData() == "brown_conrady")
        self._editing = False
        self._sync_button()
        self.scene_loaded.emit(scene)
        self.set_status("已载入照片与标注。")
        self._redraw()
        return True

    def _append(self, values):
        row = self.table.rowCount()
        self.table.insertRow(row)
        for column, value in enumerate(values):
            self.table.setItem(row, column, QTableWidgetItem(str(value)))
        for column in range(7, 10):
            self._set_readonly_cell(row, column, "")

    def _input_row_count(self):
        return self._sample_start if self._sample_start is not None else self.table.rowCount()

    def annotation_labels(self):
        """Return current valid annotation identity/kind pairs without parsing coordinates."""
        labels = []
        seen = set()
        for row in range(self._input_row_count()):
            aid, kind = self._text(row, 0), self._text(row, 1)
            if aid and kind in {"point", "contour"} and (aid, kind) not in seen:
                labels.append({"id": aid, "kind": kind})
                seen.add((aid, kind))
        return tuple(labels)

    @property
    def has_scene(self):
        return self._scene is not None

    def _clear_projection_rows(self):
        if self._sample_start is None:
            return
        base = self._sample_start
        self._sample_start = None
        with QSignalBlocker(self.table):
            self.table.clearSpans()
            self.table.setRowCount(base)
            for row in range(base):
                for col in range(7, 10):
                    self._set_readonly_cell(row, col, "")

    def _set_readonly_cell(self, row, column, value):
        item = QTableWidgetItem(str(value))
        item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
        self.table.setItem(row, column, item)

    def _set_projected_row(self, row, point, format_reason):
        coords = point.get("workpiece_xyz_mm") if isinstance(point, dict) else None
        if isinstance(coords, (list, tuple)) and len(coords) >= 3:
            for column, value in enumerate(coords[:3], 7):
                self._set_readonly_cell(row, column, f"{float(value):.3f}")
            return
        reason = point.get("reason") if isinstance(point, dict) else None
        translated = (format_reason(reason) if format_reason else reason) or "无投影坐标"
        self._set_readonly_cell(row, 7, translated)
        self.table.item(row, 7).setToolTip(str(reason or translated))
        self.table.setSpan(row, 7, 1, 3)

    def set_projection_coordinates(self, result: dict | None, *, format_reason=None):
        """Display projected workpiece coordinates and edge samples beside inputs."""
        self._clear_projection_rows()
        if result is None:
            return
        base = self.table.rowCount()
        self._sample_start = base
        self._editing = True
        self.table.setUpdatesEnabled(False)
        try:
            point_outcomes = {p.get("annotation_id"): p for p in result.get("points", [])}
            ring_rows = {}
            for row in range(base):
                aid, kind, ring_id = self._text(row, 0), self._text(row, 1), self._text(row, 2)
                if kind == "point":
                    point = point_outcomes.get(aid)
                    if point is not None:
                        self._set_projected_row(row, point, format_reason)
                elif kind == "contour":
                    ring_rows.setdefault((aid, ring_id), []).append(row)

            endpoint_outcomes, missing_reasons, sample_rows = {}, {}, []
            for annotation in result.get("contours", []):
                aid = annotation.get("annotation_id", annotation.get("id"))
                for ring in annotation.get("rings", []):
                    ring_id = ring.get("ring_id", ring.get("id"))
                    rows = ring_rows.get((aid, ring_id), [])
                    segments = ring.get("segments", [])
                    reason = next((segment.get("reason") for segment in segments if segment.get("reason")), None) or ring.get("reason")
                    for input_row in rows:
                        missing_reasons.setdefault(input_row, reason)
                    for sample in ring.get("points", []):
                        t, edge = sample.get("t"), sample.get("edge_index", 0)
                        if t in (0, 1):
                            if rows:
                                vertex = edge + int(t == 1)
                                endpoint_outcomes.setdefault(rows[vertex % len(rows)], sample)
                        elif isinstance(t, (int, float)) and 0 < t < 1:
                            u, v = sample["pixel"]
                            sample_rows.append(((aid or "", f"线段采样 {edge + 1}", ring_id or "", ring.get("role", ""), "", f"{u:.3f}", f"{v:.3f}"), sample))

            for row in ring_rows.values():
                for input_row in row:
                    sample = endpoint_outcomes.get(input_row)
                    if sample is None:
                        sample = {"reason": missing_reasons.get(input_row)}
                    self._set_projected_row(input_row, sample, format_reason)

            with QSignalBlocker(self.table):
                self.table.setRowCount(base + len(sample_rows))
                for row, (values, sample) in enumerate(sample_rows, base):
                    for column, value in enumerate(values):
                        self._set_readonly_cell(row, column, value)
                    self._set_projected_row(row, sample, format_reason)
        finally:
            self.table.setUpdatesEnabled(True)
            self._editing = False

    def _text(self, row, column):
        item = self.table.item(row, column)
        return item.text().strip() if item else ""

    def _add_row(self, kind):
        row = self.table.currentRow()
        self._clear_projection_rows()
        if row >= self._input_row_count():
            row = -1
        if kind == "contour" and row >= 0 and self._text(row, 1) == kind:
            values = [self._text(row, column) for column in range(7)]
        else:
            base = "point" if kind == "point" else "outline"
            used = {self._text(index, 0) for index in range(self._input_row_count())}
            index = 1
            while f"{base}-{index}" in used:
                index += 1
            # Seed a new row at the image centre so the value is in range.
            x, y = self._image.width() // 2, self._image.height() // 2
            ring = ("outer-1", "outer", "false") if kind == "contour" else ("", "", "")
            values = (f"{base}-{index}", kind, *ring, x, y)
        self._editing = True
        self._append(values)
        self._editing = False
        self.table.setCurrentCell(self.table.rowCount() - 1, 5)
        self._changed()

    def _delete_row(self):
        row = self.table.currentRow()
        if 0 <= row < self._input_row_count():
            self._clear_projection_rows()
            self.table.removeRow(row)
            self._changed()

    def _annotations_from_rows(self, rows, width, height):
        annotations, rings = {}, {}
        for row, values in enumerate(rows):
            aid, kind, ring_id, role, closed, u, v = (str(value).strip() for value in values[:7])
            try:
                pixel = [float(u), float(v)]
                if not (0 <= pixel[0] < width and 0 <= pixel[1] < height):
                    raise ValueError
            except ValueError:
                raise ValueError(f"第 {row + 1} 行像素超出原图或无效。") from None
            if kind == "point" and aid and aid not in annotations:
                annotations[aid] = {"id": aid, "kind": kind, "pixel": pixel}
                continue
            if not aid or kind != "contour" or not ring_id or role not in {"outer", "inner"} or closed not in {"true", "false"}:
                raise ValueError(f"第 {row + 1} 行的标注 ID、类型、环角色或闭合值无效。")
            contour = annotations.setdefault(aid, {"id": aid, "kind": kind, "closed": closed == "true", "rings": []})
            if contour["kind"] != kind:
                raise ValueError(f"标注 ID 重复 · {aid}")
            key = (aid, ring_id)
            if key not in rings:
                rings[key] = {"id": ring_id, "role": role, "closed": closed == "true", "pixels": []}
                contour["rings"].append(rings[key])
            ring = rings[key]
            if (role, closed == "true") != (ring["role"], ring["closed"]):
                raise ValueError(f"环 {ring_id} 的角色和闭合值必须一致。")
            ring["pixels"].append(pixel)
        return list(annotations.values())

    def _annotations(self):
        return self._annotations_from_rows(self._input_rows(), self._image.width(), self._image.height())

    def _input_rows(self):
        return tuple(tuple(item.text() if (item := self.table.item(row, col)) is not None else ""
                           for col in range(7)) for row in range(self._input_row_count()))

    def scene_for_projection(self):
        if self._scene is None:
            raise ValueError("尚未载入缺陷场景。")
        scene = deepcopy(self._scene)
        scene["annotations"] = self._annotations()
        scene["camera"]["K"] = json.loads(self.intrinsics.text())
        scene["camera"]["T_camera_from_workpiece"] = json.loads(self.extrinsics.text())
        scene["camera"]["distortion_model"] = self.distortion_model.currentData()
        scene["camera"].pop("distortion", None)
        scene["camera"]["distortion_coefficients"] = [] if self.distortion_model.currentData() == "none" else json.loads(self.distortion_coefficients.text())
        validate_scene(scene)
        return scene

    def request_projection(self):
        if not self._active or not self.binding_valid or self._busy:
            return
        self.finish_input_edit()
        try:
            scene = self.scene_for_projection()
        except (TypeError, ValueError) as error:
            self.set_status(f"输入无效 · {error}")
            return
        self.projection_requested.emit(scene)

    def _changed(self, control=None):
        if control is not None:
            before = self._field_text[control]
            self._field_text[control] = control.text()
        if not self._editing:
            if control is not None and control.hasFocus() and self._edit_control is None:
                self._edit_control, self._edit_original = control, before
                self.input_edit_started.emit()
            self.inputs_changed.emit()
            self._redraw()

    def finish_input_edit(self):
        if self._edit_control is not None:
            self._edit_control = None
            self.input_edit_finished.emit()

    def cancel_input_edit(self):
        control = self._edit_control
        if control is None:
            return False
        control.setText(self._edit_original)
        self.finish_input_edit()
        return True

    def keyPressEvent(self, event):
        key = event.key()
        if key in (Qt.Key.Key_Z, Qt.Key.Key_Y) and event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            focus = self.focusWidget()
            if not (isinstance(focus, (QLineEdit, QPlainTextEdit)) and not focus.isReadOnly()):
                self.finish_input_edit()
                self.history_requested.emit("undo" if key == Qt.Key.Key_Z and not event.modifiers() & Qt.KeyboardModifier.ShiftModifier else "redo")
                event.accept()
                return
        if key == Qt.Key.Key_Escape:
            self.finish_input_edit()
        super().keyPressEvent(event)

    def eventFilter(self, watched, event):
        if watched is self._edit_control:
            if event.type() == QEvent.Type.FocusOut:
                self.finish_input_edit()
            elif event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
                return self.cancel_input_edit()
        return super().eventFilter(watched, event)

    def _distortion_model_changed(self, *_):
        self.distortion_coefficients.setEnabled(self.distortion_model.currentData() == "brown_conrady")
        self._changed()

    def _redraw(self):
        if self._editing or self._image.isNull():
            return
        scaled = self._image.scaled(self.image.size(), Qt.AspectRatioMode.KeepAspectRatio,
                                    Qt.TransformationMode.SmoothTransformation)
        sx = scaled.width() / self._image.width()
        sy = scaled.height() / self._image.height()
        painter = QPainter(scaled)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        def screen(pixel):
            return QPointF((pixel[0] + 0.5) * sx - 0.5, (pixel[1] + 0.5) * sy - 0.5)

        try:
            annotations = self._annotations()
        except ValueError:
            annotations = []
        selected = self._text(self.table.currentRow(), 0)
        for annotation in annotations:
            highlight = annotation["id"] == selected
            painter.setPen(QPen(QColor("#fff26e" if highlight else "#46f8fa"), 3 if highlight else 2))
            if annotation["kind"] == "point":
                painter.drawEllipse(screen(annotation["pixel"]), 5, 5)
                continue
            for ring in annotation["rings"]:
                pixels = ring["pixels"]
                edges = pixels[1:] + pixels[:1] if ring["closed"] else pixels[1:]
                for first, second in zip(pixels, edges):
                    painter.drawLine(screen(first), screen(second))
        painter.end()
        self.image.setPixmap(scaled)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._redraw()

    def highlight_annotation(self, annotation_id):
        for row in range(self.table.rowCount()):
            if self._text(row, 0) == annotation_id:
                self.table.setCurrentCell(row, 0)
                break

    def set_status(self, text, details=()):
        self.status.setText(text)
        self.diagnostics.setPlainText("\n".join(details))
        self.diagnostics.setVisible(bool(details))

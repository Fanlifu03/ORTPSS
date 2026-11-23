"""Edit original-image pixels and inspect the result of a surface projection."""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path

from PySide6.QtCore import QPointF, Qt, Signal, QSignalBlocker
from PySide6.QtGui import QColor, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QComboBox, QDialog, QFileDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QPlainTextEdit, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from core.contracts.surface_projection import scene_distortion_coefficients, scene_mesh_revision, validate_scene


SAMPLE_SCENE = Path(__file__).resolve().parents[3] / "tests" / "fixtures" / "surface_projection" / "scene.json"


class DefectProjectionDialog(QDialog):
    scene_loaded = Signal(dict)
    inputs_changed = Signal()
    projection_requested = Signal(dict)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("缺陷点与轮廓线贴面")
        self.resize(1250, 700)
        self._scene = None
        self._bound_target = None
        self._target = None
        self._active = True
        self._image = QPixmap()
        self._editing = False
        self._busy = False
        self._sample_start = None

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
        self.image = QLabel("载入场景后显示原图")
        self.image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image.setMinimumSize(380, 250)
        layout.addWidget(self.workpiece)

        self.table = QTableWidget(0, 10)
        self.table.setHorizontalHeaderLabels(("标注 ID", "类型", "环 ID", "角色", "闭合", "u", "v", "X（mm）", "Y（mm）", "Z（mm）"))
        for column, width in enumerate((78, 95, 70, 52, 48, 62, 62, 82, 82, 82)):
            self.table.setColumnWidth(column, width)
        self.table.setAlternatingRowColors(True)
        self.table.cellChanged.connect(self._changed)
        self.table.currentCellChanged.connect(lambda *_: self._redraw())
        body = QHBoxLayout()
        body.addWidget(self.image, 1)
        body.addWidget(self.table, 2)
        layout.addLayout(body, 1)

        rows = QHBoxLayout()
        point = QPushButton("添加点")
        vertex = QPushButton("添加轮廓顶点")
        delete = QPushButton("移除选中行")
        point.clicked.connect(lambda: self._add_row("point"))
        vertex.clicked.connect(lambda: self._add_row("contour"))
        delete.clicked.connect(self._delete_row)
        for button in (point, vertex, delete):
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
        self.intrinsics.textChanged.connect(self._changed)
        self.extrinsics.textChanged.connect(self._changed)
        self.distortion_model.currentIndexChanged.connect(self._distortion_model_changed)
        self.distortion_coefficients.textChanged.connect(self._changed)
        self.distortion_coefficients.setEnabled(False)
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
        self._bound_target = None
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
        self.set_status("请导入配套 STL，并载入与当前网格版本匹配的场景。")
        self._sync_button()

    def set_active(self, active: bool):
        self._active = bool(active)

    def set_target(self, target):
        """Target is (block, source, revision, frame_id, source_path)."""
        if self._target == target and target is not None:
            return
        self._target = target
        self.workpiece.setText(f"工件 {target[1]} · 版本 {target[2]} · workpiece / mm" if target else "未选择工件")
        if self._bound_target is not None and self._bound_target != target:
            self._bound_target = None
            self.set_status("结果已失效。请为当前工件版本重新载入匹配场景。")
        self._sync_button()

    def set_busy(self, busy):
        self._busy = busy
        self._sync_button()

    def _sync_button(self):
        self.project.setEnabled(self._bound_target is not None and self._bound_target == self._target and not self._busy)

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

        self._scene, self._image = scene, pixmap
        self._bound_target = target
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
        self.inputs_changed.emit()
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

    def _annotations(self):
        annotations, rings = {}, {}
        for row in range(self._input_row_count()):
            aid, kind, ring_id, role, closed, u, v = (self._text(row, k) for k in range(7))
            try:
                pixel = [float(u), float(v)]
                if not (0 <= pixel[0] < self._image.width() and 0 <= pixel[1] < self._image.height()):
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

    def request_projection(self):
        if not self.project.isEnabled():
            return
        try:
            scene = deepcopy(self._scene)
            scene["annotations"] = self._annotations()
            scene["camera"]["K"] = json.loads(self.intrinsics.text())
            scene["camera"]["T_camera_from_workpiece"] = json.loads(self.extrinsics.text())
            scene["camera"]["distortion_model"] = self.distortion_model.currentData()
            scene["camera"].pop("distortion", None)
            if self.distortion_model.currentData() == "none":
                scene["camera"]["distortion_coefficients"] = []
            else:
                scene["camera"]["distortion_coefficients"] = json.loads(self.distortion_coefficients.text())
            validate_scene(scene)
        except (TypeError, ValueError) as error:
            self.set_status(f"输入无效 · {error}")
            return
        self.projection_requested.emit(scene)

    def _changed(self, *_):
        if not self._editing:
            self.inputs_changed.emit()
            self._redraw()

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

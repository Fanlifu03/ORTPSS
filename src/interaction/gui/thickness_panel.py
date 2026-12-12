"""Dialogs and panel for ordered thickness measurements."""

from __future__ import annotations

from PySide6.QtCore import QSignalBlocker, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QFileDialog, QFormLayout,
    QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton, QSpinBox, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)


class ThicknessPanel(QWidget):
    import_requested = Signal()
    generate_requested = Signal()
    raw_visibility_changed = Signal(bool)
    field_visibility_changed = Signal(bool)
    query_mode_changed = Signal(bool)
    target_changed = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._rows = ()
        root = QVBoxLayout(self)
        bar = QHBoxLayout()
        self.target = QComboBox(self)
        self.target.setAccessibleName("膜厚工件")
        self.import_button = QPushButton("导入厚度数据…", self)
        self.generate_button = QPushButton("生成膜厚云图…", self)
        bar.addWidget(self.target, 1)
        bar.addWidget(self.import_button)
        bar.addWidget(self.generate_button)
        root.addLayout(bar)
        self.status = QLabel("请选择工件", self)
        root.addWidget(self.status)

        toggles = QHBoxLayout()
        self.raw_toggle = QCheckBox("实测点", self)
        self.field_toggle = QCheckBox("膜厚云图", self)
        self.query_toggle = QCheckBox("厚度查值", self)
        for toggle in (self.raw_toggle, self.field_toggle, self.query_toggle):
            toggles.addWidget(toggle)
        toggles.addStretch()
        root.addLayout(toggles)
        self.readout = QLabel(self)
        self.readout.setWordWrap(True)
        root.addWidget(self.readout)
        self.set_readout(None)

        self.table = QTableWidget(0, 8, self)
        self.table.setHorizontalHeaderLabels(["文件行 / 序号", "来源", "X", "Y", "Z", "原始读数", "单位", "状态"])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setAlternatingRowColors(True)
        root.addWidget(self.table, 1)

        paging = QHBoxLayout()
        self.page = QSpinBox(self)
        self.page.setRange(1, 1)
        self.page.setAccessibleName("测点页码")
        self.page_size = QSpinBox(self)
        self.page_size.setRange(10, 500)
        self.page_size.setValue(100)
        self.page_size.setSuffix(" 行/页")
        paging.addWidget(QLabel("页码", self))
        paging.addWidget(self.page)
        paging.addWidget(self.page_size)
        paging.addStretch()
        root.addLayout(paging)

        self.import_button.clicked.connect(self.import_requested)
        self.generate_button.clicked.connect(self.generate_requested)
        self.raw_toggle.toggled.connect(self.raw_visibility_changed)
        self.field_toggle.toggled.connect(self.field_visibility_changed)
        self.query_toggle.toggled.connect(self.query_mode_changed)
        self.target.currentIndexChanged.connect(lambda _: self.target_changed.emit(self.target.currentData() or ""))
        self.page.valueChanged.connect(self._render)
        self.page_size.valueChanged.connect(self._pagination)
        self.set_availability(False, False)

    def set_availability(self, can_import, can_generate):
        self.import_button.setEnabled(can_import)
        self.generate_button.setEnabled(can_generate)

    def set_targets(self, targets):
        self.target.clear()
        for item in targets:
            self.target.addItem(item["label"], item["id"])

    def set_target_status(self, target_id, text):
        if not target_id or self.target.currentData() == target_id:
            self.status.setText(text)

    def set_raw_points(self, rows):
        self._rows = rows
        self._pagination()

    def set_readout(self, readout):
        if not readout:
            self.readout.setText("在查值模式中点击测点或工件，也可点击原始数据表。")
            return
        value = readout.get("value")
        reading = f"{value:.10g} {readout['unit']}" if value is not None else None
        first = f"{readout['kind']} {reading}" if reading is not None else readout["kind"]
        self.readout.setText("\n".join(filter(None, (first, readout.get("message")))))
        return reading

    def set_layer_state(self, raw_visible, field_visible, query_mode):
        for control, state in ((self.raw_toggle, raw_visible), (self.field_toggle, field_visible),
                               (self.query_toggle, query_mode)):
            with QSignalBlocker(control):
                control.setChecked(state)

    def _pagination(self):
        size = self.page_size.value()
        with QSignalBlocker(self.page):
            self.page.setMaximum(max(1, (len(self._rows) + size - 1) // size))
        self._render()

    def _render(self):
        size = self.page_size.value()
        start = (self.page.value() - 1) * size
        rows = self._rows[start:start + size]
        self.table.setRowCount(len(rows))
        keys = ("line", "provenance", "x", "y", "z", "reading", "unit", "diagnostic")
        for index, row in enumerate(rows):
            for column, key in enumerate(keys):
                text = str(row.get(key, ""))
                item = QTableWidgetItem(text)
                item.setToolTip(text)
                self.table.setItem(index, column, item)


class ImportThicknessDialog(QDialog):
    preview_requested = Signal(dict)
    preview_invalidated = Signal()
    confirm_requested = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("导入厚度数据")
        self.resize(670, 600)
        self._preview = None
        root = QVBoxLayout(self)
        self.target_label = QLabel(self)
        root.addWidget(self.target_label)
        form = QFormLayout()
        root.addLayout(form)

        self.path = QLineEdit(self)
        browse = QPushButton("选择…", self)
        browse.clicked.connect(self._browse)
        path_row = QHBoxLayout()
        path_row.addWidget(self.path, 1)
        path_row.addWidget(browse)
        form.addRow("CSV 文件", path_row)
        self.mapping = {}
        for key, label in (("x", "X 列"), ("y", "Y 列"), ("z", "Z 列"), ("thickness", "膜厚列")):
            self.mapping[key] = QLineEdit(key, self)
            form.addRow(label, self.mapping[key])
        self.coord_unit = QComboBox(self)
        self.coord_unit.addItems(["mm", "cm", "m", "in", "µm"])
        self.thickness_unit = QComboBox(self)
        self.thickness_unit.addItems(["µm", "mm", "nm"])
        self.scale = _distance(self)
        self.scale.setValue(1)
        self.scale.setSuffix(" mm/STL 单位")
        form.addRow("坐标单位", self.coord_unit)
        form.addRow("膜厚单位", self.thickness_unit)
        form.addRow("工件尺度", self.scale)

        self.uncertainty = QLineEdit(self)
        self.uncertainty.setPlaceholderText("选填，例如 2.5")
        self.uncertainty_unit = QComboBox(self)
        self.uncertainty_unit.addItems(["µm", "mm", "nm"])
        uncertainty_row = QHBoxLayout()
        uncertainty_row.addWidget(self.uncertainty, 1)
        uncertainty_row.addWidget(self.uncertainty_unit)
        form.addRow("仪器不确定性", uncertainty_row)
        self.uncertainty_source = QLineEdit(self)
        form.addRow("不确定性来源", self.uncertainty_source)

        self.preview_label = QLabel(self)
        self.preview_label.setWordWrap(True)
        root.addWidget(self.preview_label)
        self.detail = QPlainTextEdit(self)
        self.detail.setReadOnly(True)
        root.addWidget(self.detail, 1)
        self.problem_page = QSpinBox(self)
        self.problem_page.setPrefix("问题页 ")
        self.problem_page.setRange(1, 1)
        self.problem_page.valueChanged.connect(self._render_preview)
        root.addWidget(self.problem_page)

        self.preview_button = QPushButton("预览", self)
        self.confirm_button = QPushButton("确认导入", self)
        cancel = QPushButton("取消", self)
        buttons = QHBoxLayout()
        buttons.addWidget(self.preview_button)
        buttons.addStretch()
        buttons.addWidget(self.confirm_button)
        buttons.addWidget(cancel)
        root.addLayout(buttons)
        self.preview_button.clicked.connect(self.request_preview)
        self.confirm_button.clicked.connect(self._confirm)
        cancel.clicked.connect(self.reject)
        for control in (self.path, *self.mapping.values(), self.uncertainty, self.uncertainty_source):
            control.textChanged.connect(self._invalidate)
        for control in (self.coord_unit, self.thickness_unit, self.uncertainty_unit):
            control.currentIndexChanged.connect(self._invalidate)
        self.scale.valueChanged.connect(self._invalidate)
        self.set_preview_error("请先核对列名、单位和工件尺度，再预览 CSV。")

    def _browse(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择测厚 CSV", "", "CSV 文件 (*.csv)")
        if path:
            self.path.setText(path)

    def _invalidate(self, *_):
        self.set_preview_error("输入已变更，请重新预览。")
        self.preview_invalidated.emit()

    def request_preview(self):
        data = None
        if value := self.uncertainty.text().strip():
            try:
                value = float(value)
            except ValueError:
                self.set_preview_error("测量不确定性需要有效数值。")
                return
            data = {"value": value, "unit": self.uncertainty_unit.currentText(),
                    "source": self.uncertainty_source.text().strip()}
        self.set_preview_error("正在读取 CSV…")
        self.preview_requested.emit({
            "path": self.path.text().strip(), "mapping": {key: text.text() for key, text in self.mapping.items()},
            "coordinate_unit": self.coord_unit.currentText(), "thickness_unit": self.thickness_unit.currentText(),
            "stl_scale_mm": self.scale.value(), "uncertainty": data,
        })

    def set_preview_error(self, message):
        self._preview = None
        self.confirm_button.setEnabled(False)
        self.preview_label.setText(message)
        self.detail.clear()
        self.problem_page.hide()

    def set_preview(self, preview):
        self._preview = preview
        self.target_label.setText(f"工件 {preview['target_name']} · {preview['scale_diagnostic']}")
        self.preview_label.setText(
            f"有效测点 {preview['valid_count']} / {preview['total_count']} · "
            f"坐标 {preview['coordinate_unit']} · 膜厚 {preview['thickness_unit']}"
        )
        count = len(preview["problems"])
        with QSignalBlocker(self.problem_page):
            self.problem_page.setRange(1, max(1, (count + 49) // 50))
            self.problem_page.setValue(1)
        self.problem_page.setVisible(count > 50)
        self.confirm_button.setEnabled(True)
        self._render_preview()

    def _render_preview(self, *_):
        preview = self._preview
        if preview is None:
            return
        lines = [f"SHA-256 {preview['sha256']}", "坐标范围"]
        lines.extend(f"{axis.upper()}  {low:g} – {high:g}"
                     for axis, (low, high) in preview["ranges"].items())
        lines.extend(f"第 {entry['line']} 行   {entry['xyz']}   {entry['thickness']}"
                     for entry in preview["sample"])
        problems = preview["problems"]
        offset = (self.problem_page.value() - 1) * 50
        if problems:
            lines.append(f"问题行（共 {len(problems)} 条，导入时保留为断点）")
            lines.extend(f"第 {entry['line']} 行   {entry['reason']}" for entry in problems[offset:offset + 50])
        self.detail.setPlainText("\n".join(lines))

    def _confirm(self):
        if self._preview is not None:
            self.confirm_requested.emit(self._preview["token"])


def _distance(parent, *, positive=True):
    control = QDoubleSpinBox(parent)
    control.setDecimals(6)
    control.setRange(1e-6 if positive else 0, 1e9)
    control.setSuffix(" mm")
    return control


class GenerateThicknessDialog(QDialog):
    generate_requested = Signal(dict)
    inspection_requested = Signal(dict)
    parameters_changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("生成膜厚云图")
        form = QFormLayout(self)
        form.addRow(QLabel("请按仪器的采集计划核对沿线步距和相邻扫线间距。", self))
        self.d = _distance(self, positive=False)
        self.s = _distance(self, positive=False)
        self.tolerance = _distance(self, positive=False)
        form.addRow("沿线步距 d", self.d)
        form.addRow("相邻扫线间距 s", self.s)
        form.addRow("贴面位置容差", self.tolerance)
        self.diagnostics = QPlainTextEdit(self)
        self.diagnostics.setReadOnly(True)
        self.diagnostics.setPlaceholderText("预览扫线后可核对各段的文件行号和断点。")
        form.addRow(self.diagnostics)
        self.inspect = QPushButton("预览扫线", self)
        self.submit = QPushButton("生成", self)
        self._inspection_busy = False
        for control in (self.d, self.s, self.tolerance):
            control.valueChanged.connect(self._invalidate)
        self.submit.clicked.connect(lambda: self.generate_requested.emit(self.settings()))
        self.inspect.clicked.connect(lambda: self.inspection_requested.emit(self.settings()))
        row = QHBoxLayout()
        row.addWidget(self.inspect)
        row.addWidget(self.submit)
        form.addRow(row)
        self._update()

    def _invalidate(self, *_):
        self.set_inspection(())
        self.parameters_changed.emit()

    def _update(self):
        enabled = self.d.value() > 0 and self.s.value() > 0 and not self._inspection_busy
        self.submit.setEnabled(enabled)
        self.inspect.setEnabled(enabled)

    def set_inspection(self, lines, *, busy=False):
        self._inspection_busy = busy
        self.diagnostics.setPlainText("\n".join(lines))
        self._update()

    def settings(self):
        return {
            "d_mm": self.d.value(), "s_mm": self.s.value(), "position_tolerance_mm": self.tolerance.value(),
        }


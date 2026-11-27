"""Workbench panels that render plain records and emit user intents."""

from PySide6.QtCore import QEvent, QSignalBlocker, Qt, Signal
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QScrollArea,
    QSlider,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)


class _ProjectResourceTree(QTreeWidget):
    handling_input = False

    def viewportEvent(self, event):
        kind = event.type()
        if kind == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.RightButton:
            event.accept()
            return True
        if kind not in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease, QEvent.Type.MouseButtonDblClick):
            return super().viewportEvent(event)
        self.handling_input = True
        try:
            return super().viewportEvent(event)
        finally:
            self.handling_input = False

    def keyPressEvent(self, event):
        self.handling_input = True
        try:
            super().keyPressEvent(event)
        finally:
            self.handling_input = False


class ProjectTreePanel(QWidget):
    entity_selected = Signal(object)
    model_visibility_changed = Signal(str, bool)
    expansion_changed = Signal(str, bool)
    entity_clicked = Signal(str)
    filter_started = Signal()
    filter_committed = Signal(str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._entities = {}
        self._items = {}
        self._selected_id = None
        self._filter_text = ""
        self._editing_filter = False
        layout = QVBoxLayout(self)
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索工程资源")
        self.tree = _ProjectResourceTree()
        self.tree.setHeaderHidden(True)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._empty = QLabel("当前无工程资源")
        layout.addWidget(self.search)
        layout.addWidget(self._empty)
        layout.addWidget(self.tree)
        self.search.textChanged.connect(self._filter)
        self.search.textEdited.connect(self._begin_filter)
        self.search.editingFinished.connect(self._commit_filter)
        self.tree.currentItemChanged.connect(self._on_selection_changed)
        self.tree.itemClicked.connect(lambda item, _column: self.entity_clicked.emit(
            item.data(0, Qt.ItemDataRole.UserRole),
        ))
        self.tree.customContextMenuRequested.connect(self._show_model_context_menu)
        self.tree.itemExpanded.connect(lambda item: self._expansion_changed(item, True))
        self.tree.itemCollapsed.connect(lambda item: self._expansion_changed(item, False))
        self.set_entities([])

    def set_entities(self, entities):
        expanded = {entity_id: item.isExpanded() for entity_id, item in self._items.items() if item.childCount()}
        self._entities = {entity["entity_id"]: entity for entity in entities}
        self._items = {
            entity_id: QTreeWidgetItem([entity["name"]])
            for entity_id, entity in self._entities.items()
        }
        with QSignalBlocker(self.tree):
            self.tree.clear()
            for entity_id, item in self._items.items():
                entity = self._entities[entity_id]
                item.setData(0, Qt.ItemDataRole.UserRole, entity_id)
                item.setToolTip(0, entity["name"])
                self.set_model_visible(entity_id, entity.get("visible", True))
                parent = self._items.get(entity.get("parent_id"))
                if parent is None:
                    self.tree.addTopLevelItem(item)
                else:
                    parent.addChild(item)
            self.tree.expandAll()
            for entity_id, is_expanded in expanded.items():
                if item := self._items.get(entity_id):
                    item.setExpanded(is_expanded)
        self._empty.setVisible(not entities)
        self.tree.setVisible(bool(entities))
        self._filter(self.search.text())

    def set_selected(self, entity_id):
        self._selected_id = entity_id
        with QSignalBlocker(self.tree):
            item = self._items.get(entity_id)
            self.tree.setCurrentItem(item if item and not item.isHidden() else None)

    def set_model_visible(self, entity_id, visible):
        entity = self._entities.get(entity_id)
        item = self._items.get(entity_id)
        if entity is None or item is None or entity.get("kind") != "mesh" or entity.get("source") != "live":
            return
        name = entity["name"]
        item.setText(0, name if visible else f"{name}（已隐藏）")
        palette = self.tree.palette()
        brush = (palette.brush(QPalette.ColorRole.Text) if visible else
                 palette.brush(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text))
        item.setForeground(0, brush)
        target = entity.get("projection_target")
        tooltip = name if visible else f"{name}（已隐藏）"
        if target and target[4]:
            tooltip += f"\n{target[4]}"
        item.setToolTip(0, tooltip)

    def _show_model_context_menu(self, position):
        item = self.tree.itemAt(position)
        if item is None:
            return
        entity_id = item.data(0, Qt.ItemDataRole.UserRole)
        entity = self._entities.get(entity_id)
        if (not entity or entity.get("kind") != "mesh" or entity.get("source") != "live"
                or not entity.get("block")):
            return
        visible = entity.get("visible", True)
        menu = QMenu(self.tree)
        action = menu.addAction("隐藏" if visible else "显示")
        selected = menu.exec(self.tree.viewport().mapToGlobal(position))
        if selected is action:
            self.model_visibility_changed.emit(entity["block"], not visible)
        menu.deleteLater()

    def _on_selection_changed(self, item, _previous):
        entity_id = item.data(0, Qt.ItemDataRole.UserRole) if item is not None else None
        self._selected_id = entity_id
        self.entity_selected.emit(self._entities.get(entity_id))

    def _expansion_changed(self, item, expanded):
        if self.tree.handling_input:
            self.expansion_changed.emit(item.data(0, Qt.ItemDataRole.UserRole), expanded)

    def set_entity_expanded(self, entity_id, expanded):
        item = self._items.get(entity_id)
        if item is None:
            return False
        with QSignalBlocker(self.tree):
            item.setExpanded(expanded)
        return True

    def _begin_filter(self, _text):
        if not self._editing_filter:
            self._editing_filter = True
            self.filter_started.emit()

    def _commit_filter(self):
        if self._editing_filter:
            before, after = self._filter_text, self.search.text()
            self._filter_text = after
            self._editing_filter = False
            self.filter_committed.emit(before, after)

    def set_filter_text(self, text):
        self._filter_text = text
        self._editing_filter = False
        self.search.setText(text)
        return True

    def cancel_filter(self):
        if not self._editing_filter or not self.search.hasFocus():
            return False
        text = self._filter_text
        self.set_filter_text(text)
        self.filter_committed.emit(text, text)
        return True

    def _filter(self, text):
        needle = text.strip().casefold()

        def visit(item):
            children = [visit(item.child(index)) for index in range(item.childCount())]
            matches = needle in item.text(0).casefold() or any(children)
            item.setHidden(not matches)
            return matches

        with QSignalBlocker(self.tree):
            for index in range(self.tree.topLevelItemCount()):
                visit(self.tree.topLevelItem(index))
        self.set_selected(self._selected_id)


class PropertiesPanel(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        tabs = QTabWidget()
        layout.addWidget(tabs)
        properties = QWidget()
        self.form = QFormLayout(properties)
        self.form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(properties)
        tabs.addTab(scroll, "对象属性")
        for title in ("修复判定", "工艺参数"):
            label = QLabel("当前对象暂无已提供数据")
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            tabs.addTab(label, title)
        self.set_entity(None)

    def set_entity(self, entity):
        while self.form.rowCount():
            self.form.removeRow(0)
        if entity is None:
            self.form.addRow(QLabel("未选择对象"))
            return
        fields = {
            "名称": entity["name"],
            "类型": {"mesh": "工件网格", "point": "点", "line": "线", "region": "区域"}.get(
                entity["kind"], entity["kind"],
            ),
            "来源": "样例数据" if entity["source"] == "sample" else "正常数据",
            **entity.get("properties", {}),
        }
        if display_status := entity.get("display_status"):
            fields["显示"] = display_status
        for name, value in fields.items():
            label = QLabel(str(value))
            label.setWordWrap(True)
            label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            self.form.addRow(name, label)


class _OpacitySlider(QSlider):
    gesture_started = Signal()
    gesture_finished = Signal()
    gesture_cancelled = Signal()

    def __init__(self):
        super().__init__(Qt.Orientation.Horizontal)
        self._before = None

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._before is None:
            self._before = self.value()
            self.gesture_started.emit()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        super().mouseReleaseEvent(event)
        if event.button() == Qt.MouseButton.LeftButton and self._before is not None:
            self._before = None
            self.gesture_finished.emit()

    def cancel_gesture(self):
        if self._before is None:
            return False
        before, self._before = self._before, None
        if self.isSliderDown():
            self.setSliderDown(False)
        self.setRepeatAction(QSlider.SliderAction.SliderNoAction)
        self.setValue(before)
        self.gesture_cancelled.emit()
        return True


class LayerPanel(QWidget):
    layer_visibility_changed = Signal(str, bool)
    layer_opacity_changed = Signal(str, float)
    defect_opacity_changed = Signal(str, float)
    defect_annotation_activated = Signal(str)
    opacity_started = Signal(str, str)
    opacity_finished = Signal(str, str, bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        self.defects = QTreeWidget()
        self.defects.setHeaderHidden(True)
        self.defects.setObjectName("defectLayerTree")
        self.defects.itemClicked.connect(self._activate_defect_item)
        self.defects.itemActivated.connect(self._activate_defect_item)
        layout.addWidget(self.defects)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        layout.addWidget(scroll)
        content = QWidget()
        scroll.setWidget(content)
        self._rows_layout = QVBoxLayout(content)
        self._empty = QLabel("当前无图层")
        self._rows_layout.addWidget(self._empty)
        self._rows_layout.addStretch()
        self.rows = {}
        self._defect_opacity = {"point": 1.0, "contour": 1.0}
        self._defect_sliders = {}
        self._defect_values = {}

    def set_defect_annotations(self, point_summary="", contour_summary="", entries=()):
        """Render current projection results as two selectable, grouped annotation layers."""
        self._cancel_opacity(self._defect_sliders.values())
        self._defect_sliders.clear()
        self._defect_values.clear()
        self.defects.clear()
        if not point_summary and not contour_summary:
            self.defects.hide()
            return
        self.defects.show()
        for title, summary, kinds in (("缺陷点", point_summary, {"point"}), ("轮廓线", contour_summary, {"contour"})):
            kind = next(iter(kinds))
            group = QTreeWidgetItem([f"{title}  {summary}".strip()])
            group.setFlags(group.flags() & ~Qt.ItemFlag.ItemIsSelectable)
            self.defects.addTopLevelItem(group)
            group.setExpanded(True)
            controls = QWidget()
            control_layout = QHBoxLayout(controls)
            control_layout.setContentsMargins(4, 0, 4, 0)
            heading = QLabel(f"{title}  {summary}".strip())
            control_layout.addWidget(heading)
            slider = self._opacity_slider("defect", kind)
            slider.setObjectName(f"{kind}DefectOpacity")
            slider.setAccessibleName(f"{title}不透明度")
            slider.setToolTip("不透明度")
            slider.setRange(0, 100)
            slider.setValue(round(self._defect_opacity[kind] * 100))
            value = QLabel(f"{slider.value()}%")
            slider.valueChanged.connect(lambda n, label=value: label.setText(f"{n}%"))
            slider.valueChanged.connect(lambda n, key=kind: self._set_defect_opacity(key, n))
            control_layout.addWidget(QLabel("不透明度"))
            control_layout.addWidget(slider, 1)
            control_layout.addWidget(value)
            self.defects.setItemWidget(group, 0, controls)
            self._defect_sliders[kind] = slider
            self._defect_values[kind] = value
            for entry in entries:
                if entry.get("kind") not in kinds:
                    continue
                label = f"{entry['id']}  {entry.get('status', '待计算')}"
                if entry.get("reason"):
                    label += f"  · {entry['reason']}"
                child = QTreeWidgetItem([label])
                child.setData(0, Qt.ItemDataRole.UserRole, entry['id'])
                child.setToolTip(0, entry.get("details", ""))
                group.addChild(child)

    def _set_defect_opacity(self, kind, value):
        opacity = value / 100
        self._defect_opacity[kind] = opacity
        self.defect_opacity_changed.emit(kind, opacity)

    def select_defect_annotation(self, annotation_id):
        for i in range(self.defects.topLevelItemCount()):
            group = self.defects.topLevelItem(i)
            for j in range(group.childCount()):
                child = group.child(j)
                if child.data(0, Qt.ItemDataRole.UserRole) == annotation_id:
                    self.defects.setCurrentItem(child)
                    return True
        return False

    def _activate_defect_item(self, item, _column=0):
        annotation_id = item.data(0, Qt.ItemDataRole.UserRole)
        if annotation_id:
            self.defect_annotation_activated.emit(annotation_id)

    def set_layers(self, layers):
        self._cancel_opacity(slider for _checkbox, slider in self.rows.values())
        while self._rows_layout.count() > 2:
            self._rows_layout.takeAt(1).widget().deleteLater()
        self.rows.clear()
        self._empty.setVisible(not layers)
        for layer in layers:
            layer_id = layer["layer_id"]
            row = QWidget()
            layout = QHBoxLayout(row)
            layout.setContentsMargins(0, 0, 0, 0)
            checkbox = QCheckBox(layer["name"])
            checkbox.setChecked(layer["visible"])
            opacity = self._opacity_slider("layer", layer_id)
            opacity.setAccessibleName(f"{layer['name']}不透明度")
            opacity.setToolTip("不透明度")
            opacity.setRange(0, 100)
            opacity.setValue(round(layer["opacity"] * 100))
            layout.addWidget(checkbox)
            layout.addWidget(opacity, 1)
            self._rows_layout.insertWidget(self._rows_layout.count() - 1, row)
            self.rows[layer_id] = (checkbox, opacity)
            checkbox.toggled.connect(
                lambda visible, key=layer_id: self.layer_visibility_changed.emit(key, visible)
            )
            opacity.valueChanged.connect(
                lambda value, key=layer_id: self.layer_opacity_changed.emit(key, value / 100)
            )

    def _opacity_slider(self, section, key):
        slider = _OpacitySlider()
        slider.gesture_started.connect(lambda: self.opacity_started.emit(section, key))
        slider.gesture_finished.connect(lambda: self.opacity_finished.emit(section, key, False))
        slider.gesture_cancelled.connect(lambda: self.opacity_finished.emit(section, key, True))
        return slider

    @staticmethod
    def _cancel_opacity(sliders):
        return any(slider.cancel_gesture() for slider in sliders)

    def cancel_opacity_gesture(self):
        return (self._cancel_opacity(self._defect_sliders.values())
                or self._cancel_opacity(slider for _checkbox, slider in self.rows.values()))

    def sync_opacity(self, section, key, opacity):
        if section == "defect":
            self._defect_opacity[key] = opacity
            slider = self._defect_sliders.get(key)
            if label := self._defect_values.get(key):
                label.setText(f"{round(opacity * 100)}%")
        else:
            slider = self.rows.get(key, (None, None))[1]
        if slider is not None:
            with QSignalBlocker(slider):
                slider.setValue(round(opacity * 100))

    def sync_layer_visibility(self, layer_id, visible):
        if row := self.rows.get(layer_id):
            with QSignalBlocker(row[0]):
                row[0].setChecked(visible)

    def set_empty_message(self, message):
        """Describe the current no-layer state without changing layer controls."""
        self._empty.setText(message)


def _readonly_table(headers):
    table = QTableWidget(0, len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
    table.horizontalHeader().setStretchLastSection(True)
    table.verticalHeader().hide()
    return table


class PathPointPanel(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        self._empty = QLabel("当前无路径点")
        self.table = _readonly_table(["点 ID", "序号", "路径块", "X", "Y", "Z", "坐标系 / 单位", "段类型"])
        layout.addWidget(self._empty)
        layout.addWidget(self.table)
        self.set_points([])

    def set_points(self, points):
        self._empty.setVisible(not points)
        self.table.setVisible(bool(points))
        self.table.setRowCount(len(points))
        for row, point in enumerate(points):
            xyz = point.get("xyz") or ("未提供",) * 3
            values = (
                point["point_id"], point["index"], point["block_id"], *xyz,
                f"{point['frame']} / {point['unit']}", point["segment_type"],
            )
            for column, value in enumerate(values):
                self.table.setItem(row, column, QTableWidgetItem(str(value)))


class TaskPanel(QWidget):
    selection_changed = Signal()
    clear_finished_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        self._empty = QLabel("当前无任务")
        self.table = _readonly_table(["任务 ID", "动作", "状态", "进度", "来源", "说明"])
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._cancel = QToolButton()
        self._rerun = QToolButton()
        self._clear_finished = QToolButton()
        self._clear_finished.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self._clear_finished.setText("清空已完成任务")
        self._clear_finished.setObjectName("clearFinishedTasksButton")
        self._clear_finished.setEnabled(False)
        self._clear_finished.clicked.connect(self.clear_finished_requested)
        controls = QHBoxLayout()
        controls.addStretch()
        controls.addWidget(self._cancel)
        controls.addWidget(self._rerun)
        controls.addWidget(self._clear_finished)
        layout.addWidget(self._empty)
        layout.addWidget(self.table)
        layout.addLayout(controls)
        self.table.itemSelectionChanged.connect(self.selection_changed)
        self._tasks = []
        self.set_tasks([])

    def set_cancel_action(self, action):
        self._cancel.setDefaultAction(action)

    def set_rerun_action(self, action):
        self._rerun.setDefaultAction(action)

    def set_clear_finished_visible(self, visible: bool):
        self._clear_finished.setVisible(visible)

    def set_clear_finished_enabled(self, enabled: bool):
        self._clear_finished.setEnabled(enabled)

    def set_tasks(self, tasks):
        selected = self.selected_task()
        selected_id = selected.get("task_id") if selected else None
        self._tasks = list(tasks)
        self._empty.setVisible(not tasks)
        self.table.setVisible(bool(tasks))
        with QSignalBlocker(self.table):
            self.table.selectionModel().clear()
            self.table.setRowCount(len(tasks))
            for row, task in enumerate(tasks):
                status = task["status"]
                progress = task.get("progress")
                live_import = task.get("source") == "live" and task.get("action_id") == "import.workpiece"
                if live_import:
                    display_progress = progress if progress is not None else 0.0
                    if status == "succeeded":
                        display_progress = 1.0
                    progress_text = f"{max(0, min(100, int(display_progress * 100)))}%"
                else:
                    progress_text = "—" if progress is None else f"{progress:.0%}"
                values = (
                    task.get("task_id", task.get("request_id")), task["action_id"],
                    {"queued": "排队", "running": "运行", "cancelling": "取消中",
                     "succeeded": "成功", "failed": "失败", "cancelled": "已取消",
                     "stale": "已过期"}.get(status, status),
                    progress_text,
                    "样例数据" if task["source"] == "sample" else "正常数据",
                    task["message"] or task.get("block") or "",
                )
                for column, value in enumerate(values):
                    item = QTableWidgetItem(str(value))
                    item.setToolTip(str(value))
                    self.table.setItem(row, column, item)
                if selected_id and task.get("task_id") == selected_id:
                    self.table.selectRow(row)
        self.selection_changed.emit()

    def selected_task(self):
        rows = self.table.selectionModel().selectedRows()
        return self._tasks[rows[0].row()] if rows else None


class WorkbenchPanels:
    def __init__(self, parent=None):
        self.project_tree = ProjectTreePanel(parent)
        self.properties = PropertiesPanel(parent)
        self.layers = LayerPanel(parent)
        self.path_points = PathPointPanel(parent)
        self.tasks = TaskPanel(parent)

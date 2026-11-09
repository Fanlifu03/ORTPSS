"""Workbench panels that render plain records and emit user intents."""

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QScrollArea,
    QSlider,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)


class ProjectTreePanel(QWidget):
    entity_selected = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._entities = {}
        self._items = {}
        layout = QVBoxLayout(self)
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索工程资源")
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self._empty = QLabel("当前无工程资源")
        layout.addWidget(self.search)
        layout.addWidget(self._empty)
        layout.addWidget(self.tree)
        self.search.textChanged.connect(self._filter)
        self.tree.currentItemChanged.connect(self._on_selection_changed)
        self.set_entities([])

    def set_entities(self, entities):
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
                parent = self._items.get(entity.get("parent_id"))
                if parent is None:
                    self.tree.addTopLevelItem(item)
                else:
                    parent.addChild(item)
            self.tree.expandAll()
        self._empty.setVisible(not entities)
        self.tree.setVisible(bool(entities))
        self._filter(self.search.text())

    def set_selected(self, entity_id):
        with QSignalBlocker(self.tree):
            item = self._items.get(entity_id)
            self.tree.setCurrentItem(item if item and not item.isHidden() else None)

    def _on_selection_changed(self, item, _previous):
        entity_id = item.data(0, Qt.ItemDataRole.UserRole) if item is not None else None
        self.entity_selected.emit(self._entities.get(entity_id))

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
        for name, value in fields.items():
            label = QLabel(str(value))
            label.setWordWrap(True)
            label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            self.form.addRow(name, label)


class LayerPanel(QWidget):
    layer_visibility_changed = Signal(str, bool)
    layer_opacity_changed = Signal(str, float)

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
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

    def set_layers(self, layers):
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
            opacity = QSlider(Qt.Orientation.Horizontal)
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
    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        self._empty = QLabel("当前无任务")
        self.table = _readonly_table(["任务 ID", "动作", "状态", "来源", "说明"])
        layout.addWidget(self._empty)
        layout.addWidget(self.table)
        self.set_tasks([])

    def set_tasks(self, tasks):
        self._tasks = list(tasks)
        self._empty.setVisible(not tasks)
        self.table.setVisible(bool(tasks))
        self.table.setRowCount(len(tasks))
        for row, task in enumerate(tasks):
            status = task["status"]
            values = (
                task.get("task_id", task.get("request_id")), task["action_id"],
                {"failed": "失败", "cancelled": "已取消", "stale": "已过期"}.get(status, status),
                "样例数据" if task["source"] == "sample" else "正常数据", task["message"],
            )
            for column, value in enumerate(values):
                self.table.setItem(row, column, QTableWidgetItem(str(value)))

    def selected_task(self):
        row = self.table.currentRow()
        return self._tasks[row] if 0 <= row < len(self._tasks) else None


class WorkbenchPanels:
    def __init__(self, parent=None):
        self.project_tree = ProjectTreePanel(parent)
        self.properties = PropertiesPanel(parent)
        self.layers = LayerPanel(parent)
        self.path_points = PathPointPanel(parent)
        self.tasks = TaskPanel(parent)

"""资源监控面板 (ResourceMonitorPanel)。

交互层 GUI 组件（src/interaction/gui/，与主窗口同层）：
- 界面布局来自同目录 `resource_monitor_panel.ui`（运行时经 QUiLoader 加载）
- QTimer 周期发起快照**请求**：经输入交互器 -> 高频节流 -> 业务层
  （resource_monitor 信号）-> 服务层资源管理器 snapshot
- 快照数据沿成果通路**推送**回来（显示模块 -> 成果调度器 -> 输出交互器 ->
  Qt 信号 -> MainWindow 转发 update_snapshot），表格展示三列：
  文件名 / 状态 / PCA 全参数（主轴方向 / 各轴方差 / 质心）
- 由 MainWindow 以停靠窗口（QDockWidget）承载，主窗口视图菜单勾选显示
  （默认隐藏，按下按钮后显示；不可见时暂停请求）
"""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QFile, QTimer
from PySide6.QtGui import QColor
from PySide6.QtUiTools import QUiLoader
from PySide6.QtWidgets import (
    QAbstractItemView,
    QLabel,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

# .ui 文件位置（与模块同目录）
_UI_PATH = Path(__file__).resolve().parent / "resource_monitor_panel.ui"

_STATE_COLORS = {"活动": QColor("#1c7c31"), "已关闭": QColor("#8a8a8a")}

class ResourceMonitorPanel(QWidget):
    """资源监控面板：周期轮询快照提供器，展示动态内存块与标签值。"""

    def __init__(self, parent: Any | None = None) -> None:
        super().__init__(parent)
        self._request: Callable[[], bool] | None = None

        # 1. 从 .ui 文件加载界面（作为本控件的子控件）
        self._load_ui()

        # 2. 取子控件
        self._table = self._child(QTableWidget, "blocksTable")
        self._status = self._child(QLabel, "statusLabel")
        self._spin = self._child(QSpinBox, "refreshSpin")
        self._btn = self._child(QPushButton, "refreshBtn")
        self._edit_pca_btn = self._child(QPushButton, "editPcaBtn")

        # 3. 表格展示配置（只读、整行选择、末列拉伸；两列：文件名 / 状态）
        table = self._table
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setAlternatingRowColors(True)
        table.verticalHeader().setVisible(False)
        table.horizontalHeader().setStretchLastSection(True)
        table.setColumnWidth(0, 130)
        table.setColumnWidth(1, 56)

        # 4. 刷新控件：定时器 + 手动刷新 + 间隔调节
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.CoarseTimer)
        self._timer.timeout.connect(self._send_request)
        self._btn.clicked.connect(self._send_request)
        self._spin.valueChanged.connect(self._on_interval_changed)
        self._select_callback: Callable[[str | None, str | None], None] | None = None
        self._edit_pca_callback: Callable[[], None] | None = None
        self._last_rows: list[dict] = []
        self._selected_name: str | None = None  # 快照刷新时保持选中（按文件名）

    # ------------------------------------------------------------------
    # .ui 加载
    # ------------------------------------------------------------------

    def _load_ui(self) -> None:
        """从 .ui 文件加载界面，作为本控件的唯一子布局。"""
        loader = QUiLoader()
        file = QFile(str(_UI_PATH))
        if not file.open(QFile.OpenModeFlag.ReadOnly):
            raise RuntimeError(f"无法打开 UI 文件: {_UI_PATH}")
        try:
            loaded = loader.load(file, self)
            if loaded is None:
                raise RuntimeError(f"加载 UI 文件失败: {_UI_PATH}")
        finally:
            file.close()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.addWidget(loaded)

    def _child(self, cls: type, name: str) -> Any:
        """按类型与对象名查找 .ui 子控件（缺失即报错）。"""
        widget = self.findChild(cls, name)
        if widget is None:
            raise RuntimeError(f"UI 文件缺少控件: {name}（{_UI_PATH.name}）")
        return widget

    # ------------------------------------------------------------------
    # 数据注入与轮询
    # ------------------------------------------------------------------

    def set_request_callback(self, callback: Callable[[], bool] | None) -> None:
        """注入快照请求回调（交互层输入交互器入口，装配时接线）。"""
        self._request = callback

    def set_select_callback(
        self, callback: Callable[[str | None, str | None], None] | None
    ) -> None:
        """注入选中回调（面板选中模型 -> 主窗口 -> 视口高亮 + pca 请求联动）。"""
        self._select_callback = callback
        self._table.itemSelectionChanged.connect(self._on_selection_changed)

    def set_edit_pca_callback(self, callback: Callable[[], None] | None) -> None:
        """注入「编辑 PCA」回调（打开 PCA 编辑对话框，数值化修改位姿）。"""
        self._edit_pca_callback = callback
        self._edit_pca_btn.clicked.connect(self._on_edit_pca)

    def _on_edit_pca(self) -> None:
        """编辑 PCA 按钮：通知主窗口打开 PCA 编辑对话框。"""
        if self._edit_pca_callback is not None:
            self._edit_pca_callback()

    def selected_pca(self) -> dict | None:
        """当前选中行的 pca 值（来自快照；无选中 / 未计算返回 None）。"""
        selection = self._table.selectionModel()
        rows = selection.selectedRows() if selection is not None else []
        if not rows or rows[0].row() >= len(self._last_rows):
            return None
        items = dict(self._last_rows[rows[0].row()].get("items") or [])
        pca = items.get("pca")
        return pca if isinstance(pca, dict) else None
    def _on_selection_changed(self) -> None:
        """选中行变化：回调选中模型的文件名与块名（无选中传 None）。"""
        if self._select_callback is None:
            return
        selection = self._table.selectionModel()
        rows = selection.selectedRows() if selection is not None else []
        filename = block = None
        if rows:
            row = rows[0].row()
            item = self._table.item(row, 0)
            filename = item.text() if item is not None else None
            if 0 <= row < len(self._last_rows):
                block = self._last_rows[row].get("block")
        self._select_callback(filename, block)

    def select_model_by_name(self, name: str) -> bool:
        """按文件名选中模型行（视口拾取 -> 面板联动）；未找到返回 False。"""
        for row in range(self._table.rowCount()):
            item = self._table.item(row, 0)
            if item is not None and item.text() == name:
                self._table.selectRow(row)
                self._table.scrollToItem(item)
                return True
        return False

    def selected_filename(self) -> str | None:
        """当前选中行的文件名（无选中返回 None）。"""
        selection = self._table.selectionModel()
        rows = selection.selectedRows() if selection is not None else []
        if not rows:
            return None
        item = self._table.item(rows[0].row(), 0)
        return item.text() if item is not None else None

    def selected_block(self) -> str | None:
        """当前选中行对应的块名（无选中返回 None）。"""
        selection = self._table.selectionModel()
        rows = selection.selectedRows() if selection is not None else []
        if not rows or rows[0].row() >= len(self._last_rows):
            return None
        return self._last_rows[rows[0].row()].get("block")

    def _send_request(self) -> None:
        """发起一次快照请求（QTimer 周期 / 立即刷新按钮共用）。"""
        if self._request is not None:
            self._request()

    def start(self, interval_ms: int | None = None) -> None:
        """启动周期请求（面板显示时由 showEvent 自动触发）。"""
        if interval_ms is not None:
            self._spin.setValue(int(interval_ms))
        self._timer.start(self._spin.value())

    def stop(self) -> None:
        """停止周期请求。"""
        self._timer.stop()

    def _on_interval_changed(self, ms: int) -> None:
        """刷新间隔调整（请求中即时生效）。"""
        if self._timer.isActive():
            self._timer.start(ms)

    def showEvent(self, event: Any) -> None:
        """面板可见时恢复周期请求。"""
        super().showEvent(event)
        if self._request is not None and not self._timer.isActive():
            self._timer.start(self._spin.value())

    def hideEvent(self, event: Any) -> None:
        """面板不可见（用户关闭停靠 / 按钮）时暂停请求，节省开销。"""
        super().hideEvent(event)
        self._timer.stop()

    # ------------------------------------------------------------------
    # 快照推送（成果通路回传，MainWindow 转发）
    # ------------------------------------------------------------------

    def update_snapshot(self, rows: list[dict]) -> None:
        """接收服务层推送的快照并刷新表格（MainWindow 经 Qt 信号转发）。"""
        self._populate(rows)

    def _populate(self, rows: list[dict]) -> None:
        """按快照重建表格行（每块一行：文件名 + 状态 + PCA 全参数）。

        周期刷新会重建表格：按文件名保持选中行（联动状态不被刷掉）。
        """
        self._last_rows = list(rows)
        self._selected_name = self.selected_filename()
        table = self._table
        table.blockSignals(True)  # 重建期间屏蔽选中回调（恢复选中后再放行）
        table.setRowCount(0)
        for entry in rows:
            block = str(entry.get("block", "—"))
            state = "已关闭" if entry.get("closed") else "活动"
            items = dict(entry.get("items") or [])
            filename = str(items.get("source", block))
            self._append_row(
                filename, state, self._format_pca(items.get("pca"))
            )
        restored = False
        if self._selected_name is not None:
            for row in range(table.rowCount()):
                item = table.item(row, 0)
                if item is not None and item.text() == self._selected_name:
                    table.selectRow(row)
                    restored = True
                    break
        table.blockSignals(False)
        if not restored and self._selected_name is not None:
            self._selected_name = None  # 模型已不在面板中，清除联动选中
        self._set_status(
            f"内存块 {len(rows)} · 刷新于 {time.strftime('%H:%M:%S')}"
        )

    def _append_row(self, filename: str, state: str, pca: str) -> None:
        """追加表格一行（状态列着色、PCA 列多行文本，单元格只读）。"""
        table = self._table
        row = table.rowCount()
        table.insertRow(row)
        table.setRowHeight(row, 72)  # PCA 列多行文本（4 行）
        for column, text in enumerate((filename, state, pca)):
            item = QTableWidgetItem(text)
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            color = _STATE_COLORS.get(text)
            if color is not None and column == 1:
                item.setForeground(color)
            table.setItem(row, column, item)

    def _set_status(self, text: str, error: bool = False) -> None:
        """更新状态标签（错误红色显示）。"""
        self._status.setText(text)
        self._status.setStyleSheet("color: #b00020;" if error else "")

    @staticmethod
    def _format_pca(pca: Any) -> str:
        """PCA 列：全部参数（主轴方向 / 各轴方差 / 质心，多行文本）。

        - 主轴 i: [x, y, z]（单位方向向量，方差降序）
        - 方差: v1 / v2 / v3
        - 质心: [x, y, z]；未计算（退化网格）显示 —
        """
        if not isinstance(pca, dict):
            return "—"
        axes = pca.get("axes") or []
        values = pca.get("values") or []
        if not axes or not values:
            return "—"
        lines = []
        for i, axis in enumerate(axes, 1):
            axis_text = ", ".join(f"{c:+.2f}" for c in axis)
            value = values[i - 1]
            value_text = f"{value:.2f}" if isinstance(value, (int, float)) else "?"
            lines.append(f"主轴{i}: [{axis_text}] {value_text}")
        center = pca.get("center")
        if center:
            center_text = ", ".join(f"{c:.2f}" for c in center)
            lines.append(f"质心: [{center_text}]")
        return "\n".join(lines)

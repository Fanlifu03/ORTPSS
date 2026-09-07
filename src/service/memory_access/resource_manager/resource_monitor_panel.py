"""资源监控面板 (ResourceMonitorPanel)。

资源管理器的自包含 UI（与本模块同处 resource_manager/ 文件夹）：
- 界面布局来自同目录 `resource_monitor_panel.ui`（运行时经 QUiLoader 加载）
- QTimer 周期轮询「快照提供器」，表格展示：内存块 / 版本 / 状态 / 标签路径 / 数据预览
- 快照提供器由资源管理器门面注入（ResourceManager.create_panel 绑定 snapshot）：
  块元数据取自核心层动态内存管理器，标签值经监控器 -> 内存读取模块 ->
  线程处理器读取（静默模式）；整个监控功能不与上层交流，只向下读取
- 由装配层（main.py）经 MainWindow 以停靠窗口（QDockWidget）承载，
  程序运行时直接显示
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

_PREVIEW_LIMIT = 48
_STATE_COLORS = {"活动": QColor("#1c7c31"), "已关闭": QColor("#8a8a8a")}


class ResourceMonitorPanel(QWidget):
    """资源监控面板：周期轮询快照提供器，展示动态内存块与标签值。"""

    def __init__(self, parent: Any | None = None) -> None:
        super().__init__(parent)
        self._provider: Callable[[], list[dict]] | None = None

        # 1. 从 .ui 文件加载界面（作为本控件的子控件）
        self._load_ui()

        # 2. 取子控件
        self._table = self._child(QTableWidget, "blocksTable")
        self._status = self._child(QLabel, "statusLabel")
        self._spin = self._child(QSpinBox, "refreshSpin")
        self._btn = self._child(QPushButton, "refreshBtn")

        # 3. 表格展示配置（只读、整行选择、末列拉伸）
        table = self._table
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setAlternatingRowColors(True)
        table.verticalHeader().setVisible(False)
        table.horizontalHeader().setStretchLastSection(True)
        for column, width in ((0, 100), (1, 56), (2, 64), (3, 130)):
            table.setColumnWidth(column, width)

        # 4. 刷新控件：定时器 + 手动刷新 + 间隔调节
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.CoarseTimer)
        self._timer.timeout.connect(self.refresh)
        self._btn.clicked.connect(self.refresh)
        self._spin.valueChanged.connect(self._on_interval_changed)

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

    def set_provider(self, provider: Callable[[], list[dict]] | None) -> None:
        """注入快照提供器（返回行数据列表），注入后立即刷新一次。"""
        self._provider = provider
        self.refresh()

    def start(self, interval_ms: int | None = None) -> None:
        """启动周期轮询（装配时调用；间隔由界面微调框决定）。"""
        if interval_ms is not None:
            self._spin.setValue(int(interval_ms))
        self._timer.start(self._spin.value())

    def stop(self) -> None:
        """停止周期轮询。"""
        self._timer.stop()

    def _on_interval_changed(self, ms: int) -> None:
        """刷新间隔调整（轮询中即时生效）。"""
        if self._timer.isActive():
            self._timer.start(ms)

    def showEvent(self, event: Any) -> None:
        """面板可见时恢复轮询。"""
        super().showEvent(event)
        if self._provider is not None and not self._timer.isActive():
            self._timer.start(self._spin.value())

    def hideEvent(self, event: Any) -> None:
        """面板不可见（用户关闭停靠）时暂停轮询，节省开销。"""
        super().hideEvent(event)
        self._timer.stop()

    # ------------------------------------------------------------------
    # 刷新与展示
    # ------------------------------------------------------------------

    def refresh(self) -> None:
        """读取快照并刷新表格（失败保留上次数据，状态栏提示）。"""
        provider = self._provider
        if provider is None:
            self._set_status("快照提供器未连接（等待装配层注入）", error=True)
            return
        try:
            rows = provider()
        except Exception as exc:  # noqa: BLE001
            self._set_status(f"快照读取失败: {exc}", error=True)
            return
        self._populate(rows)

    def _populate(self, rows: list[dict]) -> None:
        """按快照重建表格行（每条标签路径一行；空块单独一行）。"""
        table = self._table
        table.setRowCount(0)
        tag_count = 0
        for entry in rows:
            block = str(entry.get("block", "—"))
            version = str(entry.get("version", "—"))
            state = "已关闭" if entry.get("closed") else "活动"
            items = entry.get("items") or []
            if not items:
                self._append_row(block, version, state, "（空）", "—")
                continue
            for path, value in items:
                self._append_row(
                    block, version, state, str(path), self._preview(value)
                )
                tag_count += 1
        self._set_status(
            f"内存块 {len(rows)} · 标签 {tag_count} · 刷新于 {time.strftime('%H:%M:%S')}"
        )

    def _append_row(self, block: str, version: str, state: str, path: str, preview: str) -> None:
        """追加表格一行（状态列着色，单元格只读）。"""
        table = self._table
        row = table.rowCount()
        table.insertRow(row)
        for column, text in enumerate((block, version, state, path, preview)):
            item = QTableWidgetItem(text)
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            color = _STATE_COLORS.get(text)
            if color is not None and column == 2:
                item.setForeground(color)
            table.setItem(row, column, item)

    def _set_status(self, text: str, error: bool = False) -> None:
        """更新状态标签（错误红色显示）。"""
        self._status.setText(text)
        self._status.setStyleSheet("color: #b00020;" if error else "")

    # ------------------------------------------------------------------
    # 数据预览
    # ------------------------------------------------------------------

    @staticmethod
    def _preview(value: Any) -> str:
        """把任意标签值压成一行短预览（类型 + 长度，或截断文本）。"""
        if value is None:
            return "—"
        if isinstance(value, str):
            return value if len(value) <= _PREVIEW_LIMIT else value[: _PREVIEW_LIMIT - 1] + "…"
        try:
            return f"{type(value).__name__}(len={len(value)})"
        except TypeError:  # 无长度概念的对象
            text = str(value)
            return text if len(text) <= _PREVIEW_LIMIT else text[: _PREVIEW_LIMIT - 1] + "…"

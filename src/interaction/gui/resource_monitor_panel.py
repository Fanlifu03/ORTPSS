"""Workbench diagnostics for dynamic-memory blocks."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
import time

from PySide6.QtCore import QFile, QSignalBlocker, QTimer, Qt, Signal
from PySide6.QtGui import QAction
from PySide6.QtUiTools import QUiLoader
from PySide6.QtWidgets import (
    QAbstractItemView, QHeaderView, QLabel, QLineEdit, QPlainTextEdit, QPushButton,
    QSpinBox, QTableWidget, QTableWidgetItem, QToolButton, QVBoxLayout, QWidget,
)

_UI_PATH = Path(__file__).with_suffix(".ui")


class ResourceMonitorPanel(QWidget):
    selection_changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        file = QFile(str(_UI_PATH))
        if not file.open(QFile.OpenModeFlag.ReadOnly):
            raise RuntimeError(f"无法打开 UI 文件：{_UI_PATH}")
        try:
            ui = QUiLoader().load(file, self)
        finally:
            file.close()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.addWidget(ui)

        self._table = self.findChild(QTableWidget, "blocksTable")
        self._status = self.findChild(QLabel, "statusLabel")
        self._spin = self.findChild(QSpinBox, "refreshSpin")
        self._details = self.findChild(QPlainTextEdit, "resourceDetails")
        self._filter = self.findChild(QLineEdit, "resourceFilter")
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setAlternatingRowColors(True)
        self._table.verticalHeader().hide()
        self._table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self._table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self._table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self._table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)

        self._request: Callable[[], bool] | None = None
        self._select_callback = None
        self._rows: dict[str, dict] = {}
        self._history_budget: dict | None = None
        self._selected_id: str | None = None
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.CoarseTimer)
        self._timer.timeout.connect(self.request_snapshot)
        self.findChild(QPushButton, "refreshBtn").clicked.connect(self.request_snapshot)
        self._spin.valueChanged.connect(self._on_interval_changed)
        self._filter.textChanged.connect(self._render)
        self._table.itemSelectionChanged.connect(self._on_selection_changed)

    def set_release_action(self, action: QAction) -> None:
        self.findChild(QToolButton, "releaseResourceBtn").setDefaultAction(action)

    def set_request_callback(self, callback: Callable[[], bool] | None) -> None:
        self._request = callback

    def set_select_callback(self, callback) -> None:
        self._select_callback = callback

    def request_snapshot(self) -> bool:
        if self._request is None:
            return False
        if not self._request():
            self._status.setText("快照请求失败")
            return False
        return True

    def _on_interval_changed(self, interval: int) -> None:
        if self._timer.isActive():
            self._timer.start(interval)

    def start(self, interval_ms: int | None = None) -> None:
        if interval_ms is not None:
            self._spin.setValue(interval_ms)
        if self._request is not None:
            self._timer.start(self._spin.value())

    def stop(self) -> None:
        self._timer.stop()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.request_snapshot()
        self.start()

    def hideEvent(self, event) -> None:
        self.stop()
        super().hideEvent(event)

    def update_snapshot(self, rows: list[dict], history_budget: dict | None = None) -> None:
        self._rows = {self._row_id(row): row for row in rows}
        self._history_budget = history_budget
        if self._selected_id not in self._rows:
            self._selected_id = None
        self._render()
        suffix = f" · {time.strftime('%H:%M:%S')}" if rows else ""
        retained = sum(bool(row.get("retained")) for row in rows)
        budget = next((row for row in rows if row.get("limit_bytes") is not None), None)
        usage = ""
        if budget:
            usage = f" · 保留 {budget['retained_bytes']:,}/{budget['limit_bytes']:,} 字节"
        summary = f"活动 {len(rows) - retained} · 保留 {retained}{usage}{suffix}" if rows else "无动态内存资源"
        evaluation = history_budget or {}
        limit, at = evaluation.get("L"), evaluation.get("time")
        if history_budget is None:
            summary += " · 自动预算尚未评估"
        elif limit is not None and at:
            summary += f" · 最近历史额度 {limit:,} 字节（{at}）"
        elif evaluation.get("mode") == "invalid":
            summary += " · 最近内存采样异常"
        self._status.setText(summary)

    @staticmethod
    def _row_id(row):
        return (f"retained:{row['block']}:{row.get('workpiece_frame_id')}"
                if row.get("retained") else row["block"])

    def remove_block(self, block: str, *, retained_frame=None) -> None:
        row_id = block if retained_frame is None else f"retained:{block}:{retained_frame}"
        self.update_snapshot([row for key, row in self._rows.items() if key != row_id], self._history_budget)

    def _render(self) -> None:
        needle = self._filter.text().strip().casefold()
        scroll = self._table.verticalScrollBar()
        scroll_value = scroll.value()
        with QSignalBlocker(self._table):
            self._table.setRowCount(0)
            for row_id, row in self._rows.items():
                block = row["block"]
                source = str(row.get("source", block))
                if needle not in source.casefold() and needle not in block.casefold():
                    continue
                index = self._table.rowCount()
                self._table.insertRow(index)
                state = "使用中" if row.get("busy") else (
                    "保留" if row.get("retained") else "已关闭" if row.get("closed") else "活动"
                )
                for column, value in enumerate((source, block, state, row["version"])):
                    item = QTableWidgetItem(str(value))
                    item.setToolTip(str(value))
                    item.setData(Qt.ItemDataRole.UserRole, row_id)
                    self._table.setItem(index, column, item)
                if row_id == self._selected_id:
                    self._table.selectRow(index)
            scroll.setValue(scroll_value)
        self._render_details()
        self.selection_changed.emit()

    def select_block(self, block: str | None) -> None:
        self._selected_id = block
        with QSignalBlocker(self._table):
            self._table.clearSelection()
            for row in range(self._table.rowCount()):
                if self._table.item(row, 0).data(Qt.ItemDataRole.UserRole) == block:
                    self._table.selectRow(row)
                    break
        self._render_details()
        self.selection_changed.emit()

    def _on_selection_changed(self) -> None:
        row = self.selected_resource()
        self._selected_id = self._row_id(row) if row else None
        self._render_details()
        self.selection_changed.emit()
        if self._select_callback is not None:
            if row is not None:
                self._select_callback(str(row["source"]), row["block"])
            else:
                self._select_callback(None, None)

    def selected_resource(self) -> dict | None:
        rows = self._table.selectionModel().selectedRows()
        if not rows:
            return None
        block = self._table.item(rows[0].row(), 0).data(Qt.ItemDataRole.UserRole)
        return self._rows.get(block)

    def selected_block(self) -> str | None:
        row = self.selected_resource()
        return row["block"] if row else None

    def _render_details(self) -> None:
        row = self.selected_resource()
        if row is None:
            self._details.clear()
            return
        tags = "、".join(row.get("tags", ())) or "无"
        lines = [f"标签：{tags}", "PCA"]
        if row.get("retained"):
            lines.insert(0, "恢复历史保留的模型。立即释放会同时销毁相关历史。")
        pca = row.get("pca")
        if isinstance(pca, dict):
            for index, (axis, variance) in enumerate(zip(pca.get("axes", ()), pca.get("values", ())), 1):
                direction = ", ".join(f"{value:+.3f}" for value in axis)
                lines.append(f"主轴 {index}  [{direction}]    方差 {variance:.3f}")
            if pca.get("center"):
                center = ", ".join(f"{value:.3f}" for value in pca["center"])
                lines.append(f"质心  [{center}]")
        else:
            lines.append("未提供")
        details = "\n".join(lines)
        if self._details.toPlainText() != details:
            self._details.setPlainText(details)

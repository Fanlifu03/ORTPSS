"""日志面板 (LogPanel)。

将层外日志服务的输出显示在 GUI 中（一份日志看全局）：
- 界面布局来自同目录 `log_panel.ui`（运行时经 QUiLoader 加载）
- 通过 LoggingService.add_sink 挂接
- Qt 信号 / 槽保证跨线程安全（日志可能来自任意线程）

对应架构关系：
- 各层管理器 -> 日志服务（层外横切）-> 日志面板（GUI 展示）
"""

from __future__ import annotations

from collections import deque
from pathlib import Path
from threading import Lock
from typing import Any

from PySide6.QtCore import QFile, Qt, Signal, Slot
from PySide6.QtUiTools import QUiLoader
from PySide6.QtWidgets import QLineEdit, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget

# .ui 文件位置（与模块同目录）
_UI_PATH = Path(__file__).resolve().parent / "log_panel.ui"


class LogPanel(QWidget):
    """日志面板：显示全局日志。"""

    # 跨线程追加信号（任意线程可 emit，GUI 线程槽执行）
    _append = Signal(str)

    def __init__(
        self,
        log_service: Any | None = None,
        parent: Any | None = None,
        max_blocks: int = 5000,
    ) -> None:
        super().__init__(parent)
        self._load_ui()

        self._view = self.findChild(QPlainTextEdit, "logView")
        if self._view is None:
            raise RuntimeError(f"UI 文件缺少控件: logView（{_UI_PATH.name}）")
        self._view.setReadOnly(True)
        self._view.setMaximumBlockCount(max_blocks)
        self._view.setPlaceholderText("（日志服务输出将显示在此处）")
        self._lines: deque[str] = deque(maxlen=max_blocks)
        self._filter = self.findChild(QLineEdit, "logFilter")
        self._filter.textChanged.connect(self._apply_filter)
        self.findChild(QPushButton, "clearLogBtn").clicked.connect(self.clear_log)

        self._log_service = log_service
        self._detached = False
        self._sink_lock = Lock()
        self._append.connect(self._on_append_text, Qt.ConnectionType.QueuedConnection)
        if log_service is not None:
            log_service.add_sink(self._receive_log)
            self.destroyed.connect(lambda: self.detach())

    def _receive_log(self, text: str) -> None:
        with self._sink_lock:
            if self._log_service is not None:
                self._append.emit(text)

    def detach(self) -> None:
        """停止订阅，并拦住日志线程已取得但尚未执行的回调。"""
        with self._sink_lock:
            service, self._log_service = self._log_service, None
            self._detached = True
        if service is not None:
            service.remove_sink(self._receive_log)

    def _load_ui(self) -> None:
        """从 .ui 文件加载界面，作为本控件的子布局。"""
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
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(loaded)

    @Slot(str)
    def _on_append_text(self, text: str) -> None:
        """GUI 线程内追加日志文本。"""
        if self._detached:
            return
        for line in text.splitlines():
            evicts_visible = (
                len(self._lines) == self._lines.maxlen and self._lines
                and self._matches(self._lines[0])
            )
            self._lines.append(line)
            if evicts_visible and self._filter.text().strip():
                self._apply_filter()
            elif self._matches(line):
                self._view.appendPlainText(line)

    def _matches(self, text: str) -> bool:
        return self._filter.text().strip().casefold() in text.casefold()

    def _apply_filter(self) -> None:
        self._view.setPlainText("\n".join(line for line in self._lines if self._matches(line)))

    def clear_log(self) -> None:
        """清空日志面板。"""
        self._lines.clear()
        self._view.clear()

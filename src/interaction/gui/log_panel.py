"""日志面板 (LogPanel)。

将层外日志服务的输出显示在 GUI 中（一份日志看全局）：
- 通过 LoggingService.add_sink 挂接
- Qt 信号 / 槽保证跨线程安全（日志可能来自任意线程）

对应架构关系：
- 各层管理器 -> 日志服务（层外横切）-> 日志面板（GUI 展示）
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Signal, Slot
from PySide6.QtWidgets import QPlainTextEdit


class LogPanel(QPlainTextEdit):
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
        self.setReadOnly(True)
        self.setMaximumBlockCount(max_blocks)
        self.setPlaceholderText("（日志服务输出将显示在此处）")
        self._log_service = log_service
        self._append.connect(self._on_append_text)
        if log_service is not None:
            log_service.add_sink(self._append.emit)

    @Slot(str)
    def _on_append_text(self, text: str) -> None:
        """GUI 线程内追加日志文本。"""
        self.appendPlainText(text)

    def clear_log(self) -> None:
        """清空日志面板。"""
        self.clear()

"""输出交互器 (OutputInteractor)。

接收成果内容，分发到显示与文件：
- 业务层（成果调度器）-> 输出交互器 : 输出内容
- 输出交互器 -> 显示 : 显示信号（渲染展示）
- 输出交互器 -> 文件 : 文件信号（持久化写入）

对应架构关系：
- 成果调度器 -> 输出交互器 : 输出内容
"""

from __future__ import annotations

import threading
from typing import Any, Callable


class OutputInteractor:
    """输出交互器：成果分发出口。"""

    def __init__(
        self,
        display: Any | None = None,
        file_writer: Any | None = None,
        auto_file: bool = False,
        log_service: Callable[[dict], None] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._display = display               # Display
        self._file_writer = file_writer       # FileWriter
        self._auto_file = auto_file           # 是否自动持久化（需提供路径）
        self._log_service = log_service

    def set_display(self, display: Any) -> None:
        """设置显示模块。"""
        with self._lock:
            self._display = display

    def set_file_writer(self, file_writer: Any) -> None:
        """设置文件模块。"""
        with self._lock:
            self._file_writer = file_writer

    def set_auto_file(self, auto_file: bool) -> None:
        """设置是否自动写入文件。"""
        with self._lock:
            self._auto_file = auto_file

    # ------------------------------------------------------------------
    # 输出（业务层成果 -> 交互层）
    # ------------------------------------------------------------------

    def output(self, content: Any, path: str | None = None) -> bool:
        """接收成果内容，分发到显示与文件。"""
        ok = False
        with self._lock:
            display = self._display
            file_writer = self._file_writer
            auto_file = self._auto_file
        if display is not None:
            display.show(content)
            ok = True
        if auto_file and file_writer is not None:
            target = path or self._extract_path(content)
            if target:
                file_writer.write(target, content)
                ok = True
        if self._log_service is not None:
            self._log_service({"event": "output", "ok": ok})
        return ok

    def output_to_display(self, content: Any) -> bool:
        """仅输出到显示。"""
        with self._lock:
            display = self._display
        if display is None:
            return False
        display.show(content)
        return True

    def output_to_file(self, path: str, content: Any) -> bool:
        """仅输出到文件。"""
        with self._lock:
            file_writer = self._file_writer
        if file_writer is None:
            return False
        return file_writer.write(path, content)

    # ------------------------------------------------------------------
    # 内部
    # ------------------------------------------------------------------

    @staticmethod
    def _extract_path(content: Any) -> str | None:
        """从成果内容中提取保存路径（若存在）。"""
        if isinstance(content, dict):
            p = content.get("path") or content.get("file")
            return str(p) if p else None
        return None

    def __repr__(self) -> str:
        with self._lock:
            return (
                f"OutputInteractor(display={'set' if self._display else 'none'}, "
                f"file={'set' if self._file_writer else 'none'}, "
                f"auto_file={self._auto_file})"
            )

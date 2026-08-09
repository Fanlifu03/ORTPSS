"""变更记录器 (ChangeRecorder)。

将每次写入动态内存块的修改情况记录到历史管理器，
支撑回滚 / 撤销。
"""

from __future__ import annotations

import threading
from typing import Any


class ChangeRecorder:
    """变更记录器：记录修改情况（依赖注入 HistoryManager 实例）。"""

    def __init__(self, history: Any | None = None) -> None:
        self._lock = threading.RLock()
        self._history = history  # HistoryManager 实例

    def set_history(self, history: Any) -> None:
        """设置历史管理器。"""
        with self._lock:
            self._history = history

    def record(self, change: Any) -> None:
        """记录一次修改情况。"""
        with self._lock:
            history = self._history
        if history is not None:
            record = getattr(history, "record", None)
            if callable(record):
                record(change)

    def __repr__(self) -> str:
        with self._lock:
            return f"ChangeRecorder(history={'set' if self._history is not None else 'none'})"

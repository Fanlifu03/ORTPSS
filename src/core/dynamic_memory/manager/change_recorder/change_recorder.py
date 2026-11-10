"""Deprecated, unassembled compatibility helper; it records no block writes."""

from __future__ import annotations

import threading
from typing import Any


class ChangeRecorder:
    """Legacy callback adapter. DynamicMemoryManager does not install this class."""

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

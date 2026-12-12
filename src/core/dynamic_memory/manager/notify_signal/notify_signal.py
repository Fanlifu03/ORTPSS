"""分配完成通知 (NotifySignal)。

动态内存分配完成后，向外部动态内存管理器发送分配完成信号。
"""

from __future__ import annotations

import threading
from collections.abc import Callable


class NotifySignal:
    """分配完成通知：通过回调通知外部动态内存管理器。"""

    def __init__(self, on_allocated: Callable[[str], None] | None = None) -> None:
        self._lock = threading.RLock()
        self._on_allocated = on_allocated

    def set_callback(self, callback: Callable[[str], None]) -> None:
        """设置分配完成回调（外部动态内存管理器）。"""
        with self._lock:
            self._on_allocated = callback

    def notify(self, block_id: str) -> None:
        """发送分配完成信号。"""
        with self._lock:
            callback = self._on_allocated
        if callback is not None:
            callback(block_id)

    def __repr__(self) -> str:
        with self._lock:
            has = self._on_allocated is not None
            return f"NotifySignal(callback={'set' if has else 'none'})"

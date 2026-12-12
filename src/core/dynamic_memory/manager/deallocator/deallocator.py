"""释放器 (Deallocator)。

销毁不再使用的动态内存块，回收资源。
"""

from __future__ import annotations

import threading
from typing import Any


class Deallocator:
    """释放器：销毁动态内存块。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()

    def deallocate(self, block: Any) -> None:
        """销毁动态内存块。

        块需提供 close() 清理接口；具体销毁逻辑由动态内存块实现。
        """
        with self._lock:
            close = getattr(block, "close", None)
            if callable(close):
                close()

    def __repr__(self) -> str:
        return "Deallocator()"

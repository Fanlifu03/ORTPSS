"""静态内存访问 (StaticAccess)。

经静态内存管理器同意后，读写静态内存块中的共享数据。
通过依赖注入 StaticMemoryManager 实例实现协作。
"""

from __future__ import annotations

import threading
from typing import Any


class StaticAccess:
    """静态内存访问：封装对静态内存库的访问。"""

    def __init__(self, static_memory_manager: Any | None = None) -> None:
        self._lock = threading.RLock()
        self._smgr = static_memory_manager  # StaticMemoryManager 实例

    def set_static_memory_manager(self, smgr: Any) -> None:
        """设置静态内存管理器。"""
        with self._lock:
            self._smgr = smgr

    def request_access(self, requester: str) -> bool:
        """向静态内存管理器申请同意。"""
        with self._lock:
            smgr = self._smgr
        if smgr is None:
            return False
        return smgr.request_access(requester)

    def read(
        self,
        requester: str,
        key: str,
        default: Any = None,
        block_name: str = "default",
    ) -> Any:
        """经同意后读取静态内存块数据。"""
        with self._lock:
            smgr = self._smgr
        if smgr is None:
            return default
        return smgr.read_data(requester, key, default, block_name)

    def write(
        self,
        requester: str,
        key: str,
        value: Any,
        block_name: str = "default",
    ) -> None:
        """经同意后写入静态内存块数据。"""
        with self._lock:
            smgr = self._smgr
        if smgr is None:
            return
        smgr.write_data(requester, key, value, block_name)

    def __repr__(self) -> str:
        with self._lock:
            return f"StaticAccess(smgr={'set' if self._smgr is not None else 'none'})"

"""分配器 (Allocator)。

资源管理器的子组件，负责动态内存块的**分配**：
- 经内存写入模块分配动态内存块（线程处理器执行）
- 日志事件（横切关注点）

对应架构关系：
- 资源管理器 -> 分配器 : 组合（分配职责）
- 分配器 -> 内存写入模块 : 调用写入（分配）
"""

from __future__ import annotations

import threading
from typing import Any, Callable


class Allocator:
    """分配器：经内存写入模块分配动态内存块。"""

    def __init__(
        self,
        memory_write_module: Any | None = None,
        log_service: Callable[[dict], None] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._write = memory_write_module    # MemoryWriteModule
        self._log_service = log_service

    def set_write_module(self, module: Any) -> None:
        """设置内存写入模块。"""
        with self._lock:
            self._write = module

    def allocate(
        self,
        requester: str,
        block_name: str,
        timeout: float | None = None,
    ) -> Any | None:
        """分配动态内存块（经写入模块）。"""
        with self._lock:
            write = self._write
        if write is None:
            return None
        block = write.allocate(requester, block_name, timeout=timeout)
        self._log("resource_allocate", requester, block is not None)
        return block

    # ------------------------------------------------------------------
    # 日志（横切关注点）
    # ------------------------------------------------------------------

    def _log(self, event: str, requester: str, ok: bool) -> None:
        if self._log_service is not None:
            self._log_service(
                {"event": event, "requester": requester, "ok": ok}
            )

    def __repr__(self) -> str:
        with self._lock:
            return f"Allocator(write={'set' if self._write else 'none'})"

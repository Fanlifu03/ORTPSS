"""释放器 (Releaser)。

资源管理器的子组件，负责动态内存块的**释放**：
- 经内存写入模块释放动态内存块（线程处理器执行）
- 日志事件（横切关注点）

对应架构关系：
- 资源管理器 -> 释放器 : 组合（释放职责）
- 释放器 -> 内存写入模块 : 调用写入（释放）
"""

from __future__ import annotations

import threading
from typing import Any, Callable


class Releaser:
    """释放器：经内存写入模块释放动态内存块。"""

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

    def release(
        self,
        requester: str,
        block_name: str,
        timeout: float | None = None,
    ) -> bool:
        """释放动态内存块（经写入模块）。"""
        with self._lock:
            write = self._write
        if write is None:
            return False
        ok = write.release(requester, block_name, timeout=timeout)
        self._log("resource_release", requester, ok)
        return ok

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
            return f"Releaser(write={'set' if self._write else 'none'})"

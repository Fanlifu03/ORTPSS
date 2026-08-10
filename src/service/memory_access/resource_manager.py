"""资源管理器 (ResourceManager)。

调用读取模块（监控）与写入模块（分配 / 释放）：
- 监控：经读取模块读取动态内存块数据
- 分配 / 释放：经写入模块分配 / 释放动态内存块

对应架构关系：
- 资源管理器 -> 内存读取模块 : 调用读取（监控）
- 资源管理器 -> 内存写入模块 : 调用写入（分配 / 释放）
"""

from __future__ import annotations

import threading
from typing import Any, Callable


class ResourceManager:
    """资源管理器：统一管理动态内存资源的分配、释放与监控。"""

    def __init__(
        self,
        memory_read_module: Any | None = None,
        memory_write_module: Any | None = None,
        log_service: Callable[[dict], None] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._read = memory_read_module      # MemoryReadModule
        self._write = memory_write_module    # MemoryWriteModule
        self._log_service = log_service

    def set_read_module(self, module: Any) -> None:
        """设置内存读取模块。"""
        with self._lock:
            self._read = module

    def set_write_module(self, module: Any) -> None:
        """设置内存写入模块。"""
        with self._lock:
            self._write = module

    # ------------------------------------------------------------------
    # 分配 / 释放（经写入模块）
    # ------------------------------------------------------------------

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
    # 监控（经读取模块）
    # ------------------------------------------------------------------

    def monitor(
        self,
        requester: str,
        block_name: str,
        path: str,
        callback: Callable[[Any], None] | None = None,
        default: Any = None,
        timeout: float | None = None,
    ) -> Any:
        """监控读取：经读取模块读取指定路径数据并回调。"""
        with self._lock:
            read = self._read
        if read is None:
            return default
        value = read.read(requester, block_name, path, default, timeout=timeout)
        if callback is not None:
            callback(value)
        self._log("resource_monitor", requester, True)
        return value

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
            return (
                f"ResourceManager(read={'set' if self._read else 'none'}, "
                f"write={'set' if self._write else 'none'})"
            )

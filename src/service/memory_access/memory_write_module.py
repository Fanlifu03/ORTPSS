"""内存写入模块 (MemoryWriteModule)。

经线程处理器异步写入动态内存块数据（需许可）：
- 提交写入任务到线程处理器
- 写入前校验许可（动态内存管理器 -> 线程处理器）
- 支持动态内存块分配 / 释放（资源管理器调用）

对应架构关系：
- 内存写入模块 -> 线程处理器 : 异步写入
- 资源管理器 -> 内存写入模块 : 调用写入（分配 / 释放）
"""

from __future__ import annotations

import threading
from concurrent.futures import Future
from typing import Any, Callable


class MemoryWriteModule:
    """内存写入模块：经线程处理器异步写入动态内存块数据。"""

    def __init__(
        self,
        thread_processor: Any | None = None,
        dynamic_memory_manager: Any | None = None,
        log_service: Callable[[dict], None] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._tp = thread_processor            # ThreadProcessor
        self._dyn_mgr = dynamic_memory_manager  # DynamicMemoryManager
        self._log_service = log_service

    def set_thread_processor(self, thread_processor: Any) -> None:
        """设置线程处理器。"""
        with self._lock:
            self._tp = thread_processor

    def set_dynamic_memory_manager(self, dynamic_memory_manager: Any) -> None:
        """设置动态内存管理器。"""
        with self._lock:
            self._dyn_mgr = dynamic_memory_manager

    # ------------------------------------------------------------------
    # 写入
    # ------------------------------------------------------------------

    def write_async(
        self,
        requester: str,
        block_name: str,
        path: str,
        value: Any,
        callback: Callable[[int], None] | None = None,
    ) -> Future:
        """经线程处理器异步写入；写入后回调返回新版本号。"""
        with self._lock:
            tp, dyn_mgr = self._tp, self._dyn_mgr
        if tp is None or not tp.running:
            raise RuntimeError("thread processor is not running")
        if dyn_mgr is not None and not dyn_mgr.has_permit(requester):
            raise PermissionError(f"no permit for requester: {requester!r}")

        def _task() -> int:
            block = dyn_mgr.get_block(block_name) if dyn_mgr is not None else None
            if block is None:
                raise KeyError(f"dynamic memory block not found: {block_name!r}")
            block.set(path, value)
            version = block.version
            if callback is not None:
                callback(version)
            return version

        return tp.submit(_task)

    def write(
        self,
        requester: str,
        block_name: str,
        path: str,
        value: Any,
        timeout: float | None = None,
    ) -> int:
        """同步写入：提交异步任务并等待完成，返回新版本号。"""
        future = self.write_async(requester, block_name, path, value)
        return future.result(timeout=timeout)

    # ------------------------------------------------------------------
    # 分配 / 释放（资源管理器调用）
    # ------------------------------------------------------------------

    def allocate_async(
        self,
        requester: str,
        block_name: str,
        callback: Callable[[Any], None] | None = None,
    ) -> Future:
        """经线程处理器异步分配动态内存块。"""
        with self._lock:
            tp, dyn_mgr = self._tp, self._dyn_mgr
        if tp is None or not tp.running:
            raise RuntimeError("thread processor is not running")

        def _task() -> Any | None:
            if dyn_mgr is None:
                return None
            block = dyn_mgr.allocate(block_name)
            if callback is not None:
                callback(block)
            return block

        return tp.submit(_task)

    def allocate(
        self,
        requester: str,
        block_name: str,
        timeout: float | None = None,
    ) -> Any | None:
        """同步分配动态内存块。"""
        future = self.allocate_async(requester, block_name)
        return future.result(timeout=timeout)

    def release_async(
        self,
        requester: str,
        block_name: str,
        callback: Callable[[bool], None] | None = None,
    ) -> Future:
        """经线程处理器异步释放动态内存块。"""
        with self._lock:
            tp, dyn_mgr = self._tp, self._dyn_mgr
        if tp is None or not tp.running:
            raise RuntimeError("thread processor is not running")

        def _task() -> bool:
            if dyn_mgr is None:
                return False
            ok = dyn_mgr.deallocate(block_name)
            if callback is not None:
                callback(ok)
            return ok

        return tp.submit(_task)

    def release(
        self,
        requester: str,
        block_name: str,
        timeout: float | None = None,
    ) -> bool:
        """同步释放动态内存块。"""
        future = self.release_async(requester, block_name)
        return future.result(timeout=timeout)

    def __repr__(self) -> str:
        with self._lock:
            return f"MemoryWriteModule(tp={'set' if self._tp is not None else 'none'})"

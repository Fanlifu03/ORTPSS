"""内存读取模块 (MemoryReadModule)。

经线程处理器异步读取动态内存块数据（需许可）：
- 提交读取任务到线程处理器
- 读取前校验许可（动态内存管理器 -> 线程处理器）

对应架构关系：
- 内存读取模块 -> 线程处理器 : 异步读取
"""

from __future__ import annotations

import threading
from concurrent.futures import Future
from typing import Any, Callable


class MemoryReadModule:
    """内存读取模块：经线程处理器异步读取动态内存块数据。"""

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
    # 异步读取
    # ------------------------------------------------------------------

    def read_async(
        self,
        requester: str,
        block_name: str,
        path: str,
        callback: Callable[[Any], None] | None = None,
        default: Any = None,
    ) -> Future:
        """经线程处理器异步读取；读取结果经回调返回。"""
        with self._lock:
            tp, dyn_mgr = self._tp, self._dyn_mgr
        if tp is None or not tp.running:
            raise RuntimeError("thread processor is not running")
        if dyn_mgr is not None and not dyn_mgr.has_permit(requester):
            raise PermissionError(f"no permit for requester: {requester!r}")

        def _task() -> Any:
            block = dyn_mgr.get_block(block_name) if dyn_mgr is not None else None
            if block is None:
                return default
            value = block.get(path, default)
            if callback is not None:
                callback(value)
            return value

        submit_control = getattr(tp, "submit_control", None)
        return submit_control(_task) if submit_control is not None else tp.submit(_task)

    def read(
        self,
        requester: str,
        block_name: str,
        path: str,
        default: Any = None,
        timeout: float | None = None,
    ) -> Any:
        """同步读取：提交异步任务并等待结果。"""
        future = self.read_async(requester, block_name, path, default=default)
        return future.result(timeout=timeout)

    def __repr__(self) -> str:
        with self._lock:
            return f"MemoryReadModule(tp={'set' if self._tp is not None else 'none'})"

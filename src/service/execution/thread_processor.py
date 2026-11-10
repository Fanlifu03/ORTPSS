"""线程处理器 (ThreadProcessor)。

服务层统一异步执行入口：
- 计算模块、通信模块、内存读取 / 写入模块均提交到本处理器异步执行
- 处理结果并写入动态内存块需先经动态内存管理器许可
- 由服务管理器直接管理（启动 / 停止）

对应架构关系：
- 线程处理器 -> 动态内存块 : 处理结果 / 读写（经许可）
- 动态内存管理器 -> 线程处理器 : 许可
"""

from __future__ import annotations

import threading
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any, Callable

from core.runtime_cpu import available_cpu_count


class ThreadProcessor:
    """线程处理器：基于线程池的统一异步执行器。"""

    def __init__(
        self,
        dynamic_memory_manager: Any | None = None,
        max_workers: int | None = None,
        log_service: Callable[[dict], None] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._dyn_mgr = dynamic_memory_manager   # DynamicMemoryManager
        self._log_service = log_service
        self._max_workers = available_cpu_count() if max_workers is None else max_workers
        self._executor: ThreadPoolExecutor | None = None
        self._control_executor: ThreadPoolExecutor | None = None

    # ------------------------------------------------------------------
    # 属性
    # ------------------------------------------------------------------

    @property
    def running(self) -> bool:
        """线程池是否在运行。"""
        with self._lock:
            return self._executor is not None and self._control_executor is not None

    @property
    def max_workers(self) -> int:
        """线程池容量上限。"""
        return self._max_workers

    # ------------------------------------------------------------------
    # 生命周期（服务管理器直接管理）
    # ------------------------------------------------------------------

    def start(self) -> None:
        """启动线程池。"""
        with self._lock:
            if self._executor is not None:
                return
            self._executor = ThreadPoolExecutor(
                max_workers=self._max_workers,
                thread_name_prefix="ortpss-svc",
            )
            self._control_executor = ThreadPoolExecutor(
                max_workers=max(2, min(4, self._max_workers)),
                thread_name_prefix="ortpss-control",
            )

    def stop(self, wait: bool = True, cancel_futures: bool = False) -> None:
        """停止线程池。"""
        with self._lock:
            executor, self._executor = self._executor, None
            control, self._control_executor = self._control_executor, None
        if executor is not None:
            executor.shutdown(wait=wait, cancel_futures=cancel_futures)
        if control is not None:
            control.shutdown(wait=wait, cancel_futures=cancel_futures)

    # ------------------------------------------------------------------
    # 任务提交
    # ------------------------------------------------------------------

    def submit(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Future:
        """提交异步任务，返回 Future。"""
        with self._lock:
            executor = self._executor
        if executor is None:
            raise RuntimeError("thread processor is not running; call start() first")
        return executor.submit(fn, *args, **kwargs)

    def submit_control(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Future:
        """Submit short reads, writes, and control/release work on reserved workers."""
        with self._lock:
            executor = self._control_executor
        if executor is None:
            raise RuntimeError("thread processor is not running; call start() first")
        return executor.submit(fn, *args, **kwargs)

    # ------------------------------------------------------------------
    # 许可控制（动态内存管理器 -> 线程处理器）
    # ------------------------------------------------------------------

    def request_permit(self, requester: str) -> bool:
        """申请动态内存访问许可。"""
        with self._lock:
            dyn_mgr = self._dyn_mgr
        if dyn_mgr is None:
            return False
        ok = dyn_mgr.request_permit(requester)
        self._log("permit_request", requester, ok)
        return ok

    def has_permit(self, requester: str) -> bool:
        """判断是否持有许可。"""
        with self._lock:
            dyn_mgr = self._dyn_mgr
        if dyn_mgr is None:
            return False
        return dyn_mgr.has_permit(requester)

    def revoke_permit(self, requester: str) -> None:
        """回收许可。"""
        with self._lock:
            dyn_mgr = self._dyn_mgr
        if dyn_mgr is not None:
            dyn_mgr.revoke_permit(requester)
        self._log("permit_revoke", requester, True)

    # ------------------------------------------------------------------
    # 日志（横切关注点）
    # ------------------------------------------------------------------

    def _log(self, event: str, requester: str, ok: bool) -> None:
        if self._log_service is not None:
            self._log_service({"event": event, "requester": requester, "ok": ok})

    def __repr__(self) -> str:
        with self._lock:
            return f"ThreadProcessor(running={self._executor is not None})"

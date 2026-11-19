"""计算模块 (ComputationModule)。

执行计算任务：
- 一次性计算：异步执行一次
- 进度 / 错误回传（经回调上报服务管理器）

对应架构关系：
- 一次性计算 -> 线程处理器 : 异步计算
- 执行模块 -> 服务管理器 : 进度 / 错误
"""

from __future__ import annotations

import threading
from concurrent.futures import Future
from typing import Any, Callable


class ComputationModule:
    """计算模块：执行一次性计算任务（异步）。"""

    def __init__(
        self,
        thread_processor: Any | None = None,
        log_service: Callable[[dict], None] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._tp = thread_processor            # ThreadProcessor
        self._log_service = log_service
        self._progress_callbacks: list[Callable[[str, float], None]] = []
        self._error_callbacks: list[Callable[[str, BaseException], None]] = []

    def set_thread_processor(self, thread_processor: Any) -> None:
        """设置线程处理器。"""
        with self._lock:
            self._tp = thread_processor

    # ------------------------------------------------------------------
    # 进度 / 错误回传（执行模块 -> 服务管理器）
    # ------------------------------------------------------------------

    def set_progress_callback(self, callback: Callable[[str, float], None]) -> None:
        """设置进度回传回调：callback(task_id, progress)。"""
        with self._lock:
            self._progress_callbacks.append(callback)

    def set_error_callback(self, callback: Callable[[str, BaseException], None]) -> None:
        """设置错误回传回调：callback(task_id, error)。"""
        with self._lock:
            self._error_callbacks.append(callback)

    # ------------------------------------------------------------------
    # 一次性计算
    # ------------------------------------------------------------------

    def run_oneshot(
        self,
        requester: str,
        task_id: str,
        fn: Callable[..., Any],
        *args: Any,
        on_progress: Callable[[str, float], None] | None = None,
        on_error: Callable[[str, BaseException], None] | None = None,
        inject_progress: bool = False,
        **kwargs: Any,
    ) -> Future:
        """异步执行一次性计算任务。

        任务包装：起始进度 0.0，成功后 1.0；opt-in 任务可注入 report_progress
        上报中间值，异常经错误回调回传。
        """
        with self._lock:
            tp = self._tp
        if tp is None or not tp.running:
            raise RuntimeError("thread processor is not running")

        def _task() -> Any:
            def report_progress(progress: float) -> None:
                if on_progress is not None:
                    on_progress(task_id, progress)
                self._dispatch_progress(task_id, progress)

            try:
                if inject_progress:
                    report_progress(0.0)
                    result = fn(*args, report_progress=report_progress, **kwargs)
                else:
                    if on_progress is not None:
                        on_progress(task_id, 0.0)
                    result = fn(*args, **kwargs)
            except BaseException as e:  # noqa: BLE001
                if on_error is not None:
                    on_error(task_id, e)
                self._dispatch_error(task_id, e)
                raise
            report_progress(1.0)
            return result

        return tp.submit(_task)

    # ------------------------------------------------------------------
    # 内部分发
    # ------------------------------------------------------------------

    def _dispatch_progress(self, task_id: str, progress: float) -> None:
        with self._lock:
            callbacks = list(self._progress_callbacks)
        for cb in callbacks:
            cb(task_id, progress)

    def _dispatch_error(self, task_id: str, error: BaseException) -> None:
        with self._lock:
            callbacks = list(self._error_callbacks)
        for cb in callbacks:
            cb(task_id, error)

    def __repr__(self) -> str:
        with self._lock:
            return (
                f"ComputationModule(tp={'set' if self._tp else 'none'}, "
                f"progress_cbs={len(self._progress_callbacks)}, "
                f"error_cbs={len(self._error_callbacks)})"
            )

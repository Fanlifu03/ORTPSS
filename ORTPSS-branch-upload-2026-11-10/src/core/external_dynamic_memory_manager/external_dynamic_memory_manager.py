"""外部动态内存管理器 (ExternalDynamicMemoryManager)。

负责与外部世界（服务管理器）交互：
- 接收服务管理器的任务信号（3. 任务信号）
- 发起动态内存分配（4. 分配动态内存，经动态内存管理器）
- 接收分配完成信号（分配完成通知）
- 向服务管理器返回结果（5. 返回结果）
"""

from __future__ import annotations

import threading
from typing import Any, Callable


class ExternalDynamicMemoryManager:
    """外部动态内存管理器。"""

    _TERMINAL_LIMIT = 128

    def __init__(self, dynamic_memory_manager: Any | None = None) -> None:
        self._lock = threading.RLock()
        self._dyn_mgr = dynamic_memory_manager  # DynamicMemoryManager 实例
        self._result_callback: Callable[[Any], None] | None = None  # 返回结果回调
        self._tasks: dict[str, dict[str, Any]] = {}  # 任务状态

        if dynamic_memory_manager is not None:
            dynamic_memory_manager.set_notify_callback(self._on_allocated)

    # ------------------------------------------------------------------
    # 协作注入
    # ------------------------------------------------------------------

    def set_dynamic_memory_manager(self, dyn_mgr: Any) -> None:
        """设置动态内存管理器，并挂接分配完成回调。"""
        with self._lock:
            self._dyn_mgr = dyn_mgr
            if dyn_mgr is not None:
                dyn_mgr.set_notify_callback(self._on_allocated)

    def set_result_callback(self, callback: Callable[[Any], None]) -> None:
        """设置返回结果回调（服务管理器）。"""
        with self._lock:
            self._result_callback = callback

    # ------------------------------------------------------------------
    # 任务信号（服务管理器 -> 外部动态内存管理器）
    # ------------------------------------------------------------------

    def receive_task(self, task_id: str, block_name: str = "default") -> bool:
        """接收服务管理器的任务信号，记录任务并发起分配。"""
        with self._lock:
            dyn_mgr = self._dyn_mgr
            if dyn_mgr is None:
                return False
            self._tasks.pop(task_id, None)
            self._tasks[task_id] = {"block_name": block_name, "status": "allocating"}
        self.allocate(block_name)
        return True

    # ------------------------------------------------------------------
    # 分配动态内存（外部动态内存管理器 -> 动态内存）
    # ------------------------------------------------------------------

    def allocate(self, block_name: str) -> Any | None:
        """发起动态内存分配。"""
        with self._lock:
            dyn_mgr = self._dyn_mgr
        if dyn_mgr is None:
            return None
        return dyn_mgr.allocate(block_name)

    # ------------------------------------------------------------------
    # 分配完成信号（动态内存 -> 外部动态内存管理器）
    # ------------------------------------------------------------------

    def _on_allocated(self, block_id: str) -> None:
        """分配完成回调：更新任务状态为已分配。"""
        with self._lock:
            for task in reversed(tuple(self._tasks.values())):
                if task["block_name"] == block_id:
                    task["status"] = "allocated"
                    break
            terminal = [key for key, value in self._tasks.items() if value["status"] != "allocating"]
            for key in terminal[:-self._TERMINAL_LIMIT]:
                self._tasks.pop(key, None)

    # ------------------------------------------------------------------
    # 返回结果（外部动态内存管理器 -> 服务管理器）
    # ------------------------------------------------------------------

    def return_result(self, result: Any) -> None:
        """向服务管理器返回结果。"""
        with self._lock:
            callback = self._result_callback
        if callback is not None:
            callback(result)

    # ------------------------------------------------------------------
    # 任务管理
    # ------------------------------------------------------------------

    def task_status(self, task_id: str) -> str | None:
        """查询任务状态（allocating / allocated）。"""
        with self._lock:
            task = self._tasks.get(task_id)
            return task["status"] if task else None

    def task_count(self) -> int:
        """当前任务数量。"""
        with self._lock:
            return len(self._tasks)

    def __repr__(self) -> str:
        with self._lock:
            return f"ExternalDynamicMemoryManager(tasks={len(self._tasks)})"

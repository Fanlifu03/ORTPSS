"""模型位姿模块 (ModelTransformModule)。

执行模块 / 一次性计算：对动态内存中的模型施加 4x4 位姿变换（平移 / 旋转 / 缩放）。
单任务读-变-写（与导入作业直写模式一致，不经读取 / 写入模块两趟往返）：
- 线程处理器 worker 内：block.get("mesh") -> mesh.apply_transform(T)
  -> 重算 PCA（复用 pca_lib，不重复实现）-> block.set（许可、版本自增）
- display_async 重渲染（actor 重建，位姿固化进顶点）

对应架构关系：
- 服务管理器 -> 模型位姿模块 : 调度（model_transform 信号）
- 模型位姿模块 -> 一次性计算 : 提交位姿变换作业
- 模型位姿模块 -> 动态内存块 : 处理结果落地（经线程处理器 + 许可）
- 显示模块 -> 成果调度器 : 重渲染回传
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any


class ModelTransformModule:
    """模型位姿模块：对动态内存中的模型应用 4x4 位姿变换。"""

    def __init__(
        self,
        thread_processor: Any | None = None,
        dynamic_memory_manager: Any | None = None,
        display_module: Any | None = None,
        computation_module: Any | None = None,
        log_service: Callable[[dict], None] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._tp = thread_processor                  # ThreadProcessor
        self._dyn_mgr = dynamic_memory_manager       # DynamicMemoryManager
        self._display = display_module               # DisplayModule
        self._computation = computation_module       # ComputationModule
        self._log_service = log_service

    def set_thread_processor(self, thread_processor: Any) -> None:
        """设置线程处理器。"""
        with self._lock:
            self._tp = thread_processor

    def set_dynamic_memory_manager(self, dynamic_memory_manager: Any) -> None:
        """设置动态内存管理器。"""
        with self._lock:
            self._dyn_mgr = dynamic_memory_manager

    def set_display_module(self, display_module: Any) -> None:
        """设置显示模块。"""
        with self._lock:
            self._display = display_module

    def set_computation_module(self, computation_module: Any) -> None:
        """设置计算模块。"""
        with self._lock:
            self._computation = computation_module

    # ------------------------------------------------------------------
    # 位姿变换（服务管理器调度）
    # ------------------------------------------------------------------

    def run(
        self,
        requester: str,
        task_id: str,
        block_name: str,
        matrix: list[float],
        on_progress: Callable[[str, float], None] | None = None,
        on_error: Callable[[str, BaseException], None] | None = None,
    ) -> None:
        """应用位姿变换：单任务读-变-写，异步执行并重渲染。

        - matrix：行主序 4x4 齐次变换矩阵（16 元素列表）；
        - 依赖缺失：经 on_error 回传。
        """
        with self._lock:
            tp, dyn_mgr, display, computation = (
                self._tp,
                self._dyn_mgr,
                self._display,
                self._computation,
            )
        if tp is None or dyn_mgr is None:
            self._fail(
                task_id,
                RuntimeError("thread processor / dynamic memory manager not set"),
                on_error,
            )
            return
        if computation is None:
            self._fail(task_id, RuntimeError("computation module not set"), on_error)
            return
        computation.run_oneshot(
            requester,
            task_id,
            self._transform_job,
            requester,
            block_name,
            matrix,
            on_progress=on_progress,
            on_error=on_error,
        )
        if self._log_service is not None:
            self._log_service(
                {
                    "event": "model_transform",
                    "task_id": task_id,
                    "block": block_name,
                    "ok": True,
                }
            )

    # ------------------------------------------------------------------
    # 内部：位姿变换任务（一次性计算，在线程处理器上执行）
    # ------------------------------------------------------------------

    def _transform_job(
        self, requester: str, block_name: str, matrix: list[float]
    ) -> Any:
        """在服务层线程中：读 mesh -> apply_transform -> 重算 PCA -> 直写 -> 重渲染。

        - 变换前校验许可（第二道闸门）；本作业已在线程处理器 worker 上，
          get / set 直接连块（不回投线程池）；
        - PCA 复用 pca_lib（库函数实现），位姿落地后主轴 / 质心随模型更新。
        """
        import numpy as np

        from .pca_lib import compute_pca

        with self._lock:
            tp, dyn_mgr, display = self._tp, self._dyn_mgr, self._display
        if tp is None or not tp.has_permit(requester):
            raise PermissionError(f"no permit for requester: {requester!r}")
        block = dyn_mgr.get_block(block_name)
        if block is None:
            raise KeyError(f"dynamic memory block not found: {block_name!r}")
        mesh = block.get("mesh")
        if mesh is None:
            raise ValueError(f"no mesh in block: {block_name!r}")

        try:
            transform = np.asarray(matrix, dtype=np.float64).reshape(4, 4)
        except Exception as e:  # noqa: BLE001 — 形状 / 元素非法
            raise ValueError(f"invalid transform matrix: {e}") from e
        if not np.isfinite(transform).all():
            raise ValueError("transform matrix contains non-finite values")

        mesh.apply_transform(transform)
        block.set("pca", compute_pca(mesh))  # 位姿落地后主轴 / 质心随模型更新
        block.set("mesh", mesh)
        # 显示取数：经显示模块异步从内存读回（独立读取任务，不阻塞本作业）
        if display is not None:
            display.display_async(requester, block_name, "mesh")
        return mesh

    def _fail(
        self,
        task_id: str,
        error: BaseException,
        on_error: Callable[[str, BaseException], None] | None,
    ) -> None:
        """回传错误（尽力而为）。"""
        if on_error is not None:
            on_error(task_id, error)
        if self._log_service is not None:
            self._log_service(
                {"event": "model_transform_failed", "task_id": task_id, "ok": False}
            )

    def __repr__(self) -> str:
        with self._lock:
            return (
                f"ModelTransformModule(tp={'set' if self._tp is not None else 'none'}, "
                f"display={'set' if self._display is not None else 'none'}, "
                f"computation={'set' if self._computation is not None else 'none'})"
            )

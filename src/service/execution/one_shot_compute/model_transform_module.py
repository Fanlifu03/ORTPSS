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
from concurrent.futures import Future
from copy import deepcopy
from typing import Any

from core.contracts.model_messages import ModelUpdated
from core.contracts.ui_messages import POSE_UNDO_ACTION
from .pose_history import PoseHistoryStore

_POSE_HISTORY_LIMIT = 32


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
        self._pose_history = PoseHistoryStore(_POSE_HISTORY_LIMIT)

    def history_flags(self, block_name: str) -> dict:
        with self._lock:
            manager = self._dyn_mgr
        block = manager.get_block(block_name) if manager is not None else None
        if block is None:
            return {"can_undo": False, "can_redo": False, "version": 0}
        with self._pose_history.commit_guard(block):
            return {**self._pose_history.flags(block), "version": block.version}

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
        matrix: list[float] | None,
        on_progress: Callable[[str, float], None] | None = None,
        on_error: Callable[[str, BaseException], None] | None = None,
        begin_commit: Callable[[], None] | None = None,
        history_action: str | None = None,
    ) -> Future | None:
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
        future = computation.run_oneshot(
            requester,
            task_id,
            self._transform_job,
            requester,
            block_name,
            matrix,
            begin_commit,
            history_action,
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
        return future

    # ------------------------------------------------------------------
    # 内部：位姿变换任务（一次性计算，在线程处理器上执行）
    # ------------------------------------------------------------------

    def _transform_job(
        self, requester: str, block_name: str, matrix: list[float] | None,
        begin_commit: Callable[[], None] | None = None,
        history_action: str | None = None,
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
        version, values = block.snapshot(("mesh", "pca", "source", "viewport_mesh", "workpiece_frame_id"))
        mesh = values["mesh"]
        viewport_mesh = values["viewport_mesh"]
        source = values["source"]
        workpiece_frame_id = values["workpiece_frame_id"]
        if mesh is None:
            raise ValueError(f"no mesh in block: {block_name!r}")
        source_path = mesh.metadata.get("source_path")

        history = self._pose_history.get(block, version)
        inverse = None
        if history_action:
            undoing = history_action == POSE_UNDO_ACTION
            if history is None:
                raise ValueError("当前模型的位姿历史已失效或为空")
            step = history.peek_undo() if undoing else history.peek_redo()
            if step is None:
                raise ValueError("当前模型没有可执行的位姿历史")
            transform, pca = step.old_value if undoing else step.new_value
        else:
            transform = np.asarray(matrix, dtype=np.float64).reshape(4, 4)
            if not np.isfinite(transform).all():
                raise ValueError("transform matrix contains non-finite values")
            if np.max(np.abs(transform - np.eye(4))) < 1e-8:
                if begin_commit is not None:
                    begin_commit()
                result = ModelUpdated(block_name, source or block_name, version, mesh, viewport_mesh=viewport_mesh,
                                      workpiece_frame_id=workpiece_frame_id, source_path=source_path)
                if display is not None:
                    display.dispatch_result(result)
                return mesh
            inverse = self._reversible_inverse(transform)
            old_pca = values["pca"]
        mesh = mesh.copy()
        mesh.apply_transform(transform)
        if viewport_mesh is not None:
            viewport_mesh = viewport_mesh.transform(transform, inplace=False)
        if not history_action:
            pca = compute_pca(mesh)
        else:
            pca = deepcopy(pca)
        history_old_value = (inverse, deepcopy(old_pca)) if inverse is not None else None
        history_new_value = (transform, deepcopy(pca)) if inverse is not None else None
        prepared_record = (
            self._pose_history.prepare_record(
                block_name, history_old_value, history_new_value, version + 1,
            )
            if not history_action and inverse is not None else None
        )
        if begin_commit is not None:
            begin_commit()
        with self._pose_history.commit_guard(block):
            model_data = {"pca": pca, "mesh": mesh}
            if viewport_mesh is not None:
                model_data["viewport_mesh"] = viewport_mesh
            new_version = block.set_if_version(version, model_data)
            if new_version is None:
                raise RuntimeError("模型版本已变化，请重新选择并重试")
            if history_action:
                if not self._pose_history.commit_history_move(block, new_version, undo=undoing):
                    raise RuntimeError("位姿历史在提交期间发生变化")
            elif inverse is None:
                self._pose_history.invalidate(block)
            else:
                try:
                    self._pose_history.record_prepared(block, prepared_record, new_version)
                except Exception as exc:
                    # A committed model remains successful even if bookkeeping fails.
                    self._pose_history.invalidate(block)
                    if self._log_service is not None:
                        self._log_service({
                            "event": "pose_history_record_failed",
                            "block": block_name,
                            "version": new_version,
                            "error": str(exc),
                        })
        result = ModelUpdated(block_name, source or block_name, new_version, mesh, bool(history_action), viewport_mesh,
                              workpiece_frame_id, source_path)
        # The published mesh is now immutable by convention; future operations copy it first.
        if display is not None:
            display.dispatch_result(result)
        return mesh

    @staticmethod
    def _reversible_inverse(transform):
        """Keep history only for affine matrices with a stable inverse."""
        import numpy as np

        if not np.array_equal(transform[3], [0, 0, 0, 1]):
            return None
        try:
            inverse = np.linalg.inv(transform)
            if np.linalg.norm(transform, np.inf) * np.linalg.norm(inverse, np.inf) <= 1e12:
                return inverse
        except np.linalg.LinAlgError:
            pass
        return None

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

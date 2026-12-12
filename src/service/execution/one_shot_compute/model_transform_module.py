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
from uuid import uuid4

from core.contracts.model_messages import ModelUpdated
from core.contracts.workpiece_geometry import geometry_for, set_geometry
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
        *, pose_operation_id: str | None = None, history_playback: dict | None = None,
        expected_version: int | None = None, expected_workpiece_frame_id: str | None = None,
        on_pose_commit: Callable[[dict], None] | None = None,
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
            pose_operation_id, history_playback, expected_version, expected_workpiece_frame_id,
            on_pose_commit,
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
        pose_operation_id: str | None = None, history_playback: dict | None = None,
        expected_version: int | None = None, expected_workpiece_frame_id: str | None = None,
        on_pose_commit: Callable[[dict], None] | None = None,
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
        version, values = block.snapshot(("mesh", "pca", "source", "workpiece_frame_id"))
        mesh = values["mesh"]
        source = values["source"]
        workpiece_frame_id = values["workpiece_frame_id"]
        if expected_version is not None and version != expected_version:
            raise RuntimeError("模型版本已变化，请重新执行历史操作")
        if expected_workpiece_frame_id is not None and workpiece_frame_id != expected_workpiece_frame_id:
            raise RuntimeError("工件坐标系已变化，历史操作已失效")
        if mesh is None:
            raise ValueError(f"no mesh in block: {block_name!r}")
        source_path = mesh.metadata.get("source_path")
        old_pca = values["pca"]

        history = self._pose_history.get(block, version)
        if history_playback is not None:
            return self._playback_job(
                block, block_name, version, mesh, source, workpiece_frame_id, source_path,
                history_playback, begin_commit, on_pose_commit, display,
            )
        menu_before = self._pose_history.capture_branch(block, version) if pose_operation_id else None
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
                result = ModelUpdated(block_name, source or block_name, version, mesh,
                                      restoring_pose=bool(pose_operation_id),
                                      workpiece_frame_id=workpiece_frame_id, source_path=source_path)
                self._emit_pose_receipt(on_pose_commit, pose_operation_id, block, block_name,
                                        workpiece_frame_id, version, committed=False, reversible=False,
                                        reason="identity_transform")
                if display is not None:
                    display.dispatch_result(result)
                return mesh
            inverse = self._reversible_inverse(transform)
        old_mesh = mesh
        previous_geometry = geometry_for(old_mesh)
        mesh = mesh.copy()
        mesh.apply_transform(transform)
        current_geometry = previous_geometry.transformed(transform) if previous_geometry is not None else None
        if history_action and hasattr(step, "workpiece_geometry"):
            current_geometry = step.workpiece_geometry[0 if undoing else 1]
        set_geometry(mesh, current_geometry)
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
        if prepared_record is not None:
            prepared_record.pose_operation_id = pose_operation_id or uuid4().hex
            prepared_record.workpiece_geometry = previous_geometry, current_geometry
        if begin_commit is not None:
            begin_commit()
        with self._pose_history.commit_guard(block):
            new_version = block.set_if_version(version, {"pca": pca, "mesh": mesh})
            if new_version is None:
                raise RuntimeError("模型版本已变化，请重新选择并重试")
            if history_action:
                if not self._pose_history.commit_history_move(block, new_version, undo=undoing):
                    raise RuntimeError("位姿历史在提交期间发生变化")
            elif inverse is None:
                self._pose_history.reset_menu(block, new_version)
            else:
                try:
                    self._pose_history.record_prepared(block, prepared_record, new_version)
                except Exception as exc:
                    # A committed model remains successful even if bookkeeping fails.
                    self._pose_history.reset_menu(block, new_version)
                    if self._log_service is not None:
                        self._log_service({
                            "event": "pose_history_record_failed",
                            "block": block_name,
                            "version": new_version,
                            "error": str(exc),
                        })
            self._pose_history.set_logical_endpoint(block, pose_operation_id or uuid4().hex, new_version)
            if pose_operation_id:
                self._record_workbench_pose(
                    block, block_name, workpiece_frame_id, new_version, pose_operation_id,
                    history_action, menu_before, old_mesh, old_pca, mesh, pca, transform, on_pose_commit,
                )
        result = ModelUpdated(block_name, source or block_name, new_version, mesh,
                              restoring_pose=bool(history_action or pose_operation_id), workpiece_frame_id=workpiece_frame_id,
                              source_path=source_path)
        # The published mesh is now immutable by convention; future operations copy it first.
        if display is not None:
            display.dispatch_result(result)
        return mesh

    def _record_workbench_pose(
        self, block, block_name, frame, version, operation_id, history_action, menu_before,
        old_mesh, old_pca, mesh, pca, transform, on_pose_commit,
    ):
        evicted = None
        reason = None
        try:
            inverse = self._reversible_inverse(transform)
            exact = inverse is None and self._pose_history.retain_snapshot(
                block, operation_id, (old_mesh, old_pca), (mesh, pca),
            )
            reversible = inverse is not None or exact
            if reversible:
                evicted = self._pose_history.store_operation_state(block, operation_id, {
                    "frame": frame,
                    "independent_menu": bool(history_action),
                    "before": menu_before,
                    "after": self._pose_history.capture_branch(block, version),
                    "inverse": inverse,
                    "forward": transform,
                    "old_pca": deepcopy(old_pca),
                    "new_pca": deepcopy(pca),
                    "workpiece_geometry": (geometry_for(old_mesh), geometry_for(mesh)),
                })
            else:
                reason = "snapshot_budget_exceeded"
        except Exception:
            reversible = False
            reason = "pose_recovery_retention_failed"
            self._pose_history.discard_operation(block, operation_id)
        self._emit_pose_receipt(
            on_pose_commit, operation_id, block, block_name, frame, version,
            committed=True, reversible=reversible,
            reason=reason, evicted_operation_id=evicted,
        )

    def _emit_pose_receipt(self, callback, operation_id, block, block_name, frame, version,
                           *, committed, reversible, reason=None, evicted_operation_id=None):
        if callback is not None:
            callback({
                "pose_operation_id": operation_id, "committed": committed, "effect": committed,
                "reversible": reversible, "block": block_name, "workpiece_frame_id": frame,
                "version": version, "reason": reason,
                "menu_snapshot": self._pose_history.menu_snapshot(block, version),
                "evicted_operation_id": evicted_operation_id,
            })

    def _playback_job(self, block, block_name, version, mesh, source, frame, source_path,
                      playback, begin_commit, on_pose_commit, display):
        operation_id = playback.get("pose_operation_id")
        direction = playback.get("direction")
        if direction not in ("undo", "redo"):
            raise ValueError("invalid pose playback direction")
        operation = self._pose_history.operation_state(block, operation_id)
        if operation is None or operation["frame"] != frame:
            raise ValueError("位姿操作不存在或恢复内容已失效")
        undoing = direction == "undo"
        before, after = operation["before"], operation["after"]
        expected = after if undoing else before
        current = self._pose_history.capture_branch(block, version)
        if current["logical_endpoint"] != expected["logical_endpoint"]:
            raise RuntimeError("逻辑位姿终点已变化，历史操作已失效")
        target = self._playback_menu(current, before, after, operation_id, undoing,
                                     independent_menu=operation["independent_menu"])
        replacement = self._pose_history.prepare_menu(target, version + 1)
        if operation["inverse"] is None:
            endpoint = self._pose_history.snapshot_for(block, operation_id, direction)
            if endpoint is None:
                raise ValueError("位姿操作没有可用的精确恢复快照")
            mesh, pca = endpoint
        else:
            mesh = mesh.copy()
            mesh.apply_transform(operation["inverse"] if undoing else operation["forward"])
            if "workpiece_geometry" in operation:
                set_geometry(mesh, operation["workpiece_geometry"][0 if undoing else 1])
            pca = deepcopy(operation["old_pca"] if undoing else operation["new_pca"])
        if begin_commit is not None:
            begin_commit()
        with self._pose_history.commit_guard(block):
            if self._pose_history.operation_state(block, operation_id) is not operation:
                raise RuntimeError("位姿操作的恢复记录已失效")
            new_version = block.set_if_version(version, {"pca": pca, "mesh": mesh})
            if new_version is None:
                raise RuntimeError("模型版本已变化，请重新选择并重试")
            self._pose_history.install_menu(block, target, new_version, replacement)
            self._emit_pose_receipt(on_pose_commit, operation_id, block, block_name, frame, new_version,
                                    committed=True, reversible=True)
        if display is not None:
            display.dispatch_result(ModelUpdated(
                block_name, source or block_name, new_version, mesh, restoring_pose=True,
                workpiece_frame_id=frame, source_path=source_path,
            ))
        return mesh

    @staticmethod
    def _playback_menu(current, before, after, operation_id, undoing, *, independent_menu):
        target = before if undoing else after
        if independent_menu:
            return target
        if not any(getattr(step, "pose_operation_id", None) == operation_id for step in after["records"]):
            return target
        cursor = current["cursor"]
        index = cursor - 1 if undoing else cursor
        if (current["branch"] == after["branch"] and 0 <= index < len(current["records"])
                and getattr(current["records"][index], "pose_operation_id", None) == operation_id):
            return dict(current, cursor=cursor + (-1 if undoing else 1),
                        logical_endpoint=target["logical_endpoint"])
        return dict(after, cursor=after["cursor"] - int(undoing),
                    logical_endpoint=target["logical_endpoint"])

    def release_history_session(self, session: str) -> None:
        self._pose_history.release_session(session)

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

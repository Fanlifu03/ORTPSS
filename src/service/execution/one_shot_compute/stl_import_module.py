"""STL 导入模块 (StlImportModule)。

服务层执行组件：把 STL 文件解析为网格数据并存入动态内存块。
属于执行模块，与「一次性计算（OneShotCompute）」协同：

- 块分配由服务管理器经外部动态内存管理器任务化下发（本模块之前完成，
  作业排队时块必已就位），本模块不再经资源管理器分配
- 在一次性计算（线程处理器）上用 trimesh 解析 STL 为网格，
  并计算顶点协方差 PCA（主轴 / 方差 / 质心，主轴对齐与位姿计算基础）
- 解析结果作为处理结果直接落地动态内存块（执行路径：线程处理器直写，
  写入前校验许可——不回投线程池，避免工人等待工人）
- 显示取数：经显示模块异步从内存读回（display_async -> 读取模块 ->
  线程处理器，独立读取任务），回传成果调度器显示（不阻塞本作业）

对应架构关系：
- 服务管理器 -> STL 导入模块 : 调度（stl_import 信号）
- STL 导入模块 -> 一次性计算 : 解析 STL（trimesh）
- STL 导入模块 -> 动态内存块 : 处理结果落地（经线程处理器 + 许可）
- 显示模块 -> 内存读取模块 : 获取数据（异步取数）
- 显示模块 -> 成果调度器 : 返回数据
"""

from __future__ import annotations

import os
import threading
from collections.abc import Callable
from typing import Any


class StlImportModule:
    """STL 导入模块：解析 STL（trimesh）并存入动态内存块。"""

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
        self._computation = computation_module       # ComputationModule（一次性计算）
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
    # 导入（服务管理器调度；块已由外部动态内存管理器任务化分配）
    # ------------------------------------------------------------------

    def run(
        self,
        requester: str,
        task_id: str,
        path: str,
        block_name: str = "stl_models",
        on_progress: Callable[[str, float], None] | None = None,
        on_error: Callable[[str, BaseException], None] | None = None,
    ) -> None:
        """导入 STL：在一次性计算中异步解析、直写、显示回传。

        - 调用前块已由服务管理器经外部动态内存管理器分配就位；
        - 解析（trimesh）/ 直写 / 显示在计算模块（线程处理器）上异步执行，
          进度与错误分别经 on_progress / on_error 回传。
        """
        with self._lock:
            tp, dyn_mgr, computation = (
                self._tp,
                self._dyn_mgr,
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
            self._import_job,
            requester,
            path,
            block_name,
            on_progress=on_progress,
            on_error=on_error,
        )
        if self._log_service is not None:
            self._log_service(
                {
                    "event": "stl_import",
                    "task_id": task_id,
                    "path": path,
                    "block": block_name,
                    "ok": True,
                }
            )

    # ------------------------------------------------------------------
    # 内部：导入任务（一次性计算，在线程处理器上执行）
    # ------------------------------------------------------------------

    def _import_job(
        self, requester: str, path: str, block_name: str
    ) -> Any:
        """在服务层线程中：trimesh 解析 + PCA 计算 -> 直写动态内存 -> 异步读回显示。

        - trimesh 惰性导入（解析 STL / OBJ 等为网格）；
        - PCA：顶点协方差矩阵特征分解（主轴方向 / 各轴方差 / 质心），
          作为主轴对齐、位姿计算的基础数据一并落块（退化网格记 None）；
        - 解析结果作为处理结果直接落地动态内存块（本作业已在线程处理器
          上执行，写入前校验许可后直写，不回投线程池）；
        - 显示取数经显示模块异步发起（display_async：读取模块提交独立
          读取任务，不阻塞本作业），读回后回传成果调度器
          -> 输出交互器 -> 3D 视口。
        """
        import trimesh

        mesh = trimesh.load(path)  # trimesh.Trimesh（顶点 + 面片）
        if isinstance(mesh, trimesh.Scene):
            # 多几何体场景：合并为单个网格后存储
            geoms = list(mesh.geometry.values())
            mesh = (
                trimesh.util.concatenate(geoms) if len(geoms) > 1 else geoms[0]
            )
        pca = self._compute_pca(mesh)
        # 处理结果落地：写入前校验许可（第二道闸门），经线程处理器直写
        with self._lock:
            tp, dyn_mgr, display = self._tp, self._dyn_mgr, self._display
        if tp is None or not tp.has_permit(requester):
            raise PermissionError(f"no permit for requester: {requester!r}")
        block = dyn_mgr.get_block(block_name)
        if block is None:
            raise KeyError(f"dynamic memory block not found: {block_name!r}")
        mesh.metadata["source"] = os.path.basename(path)  # 模型身份（视口拾取 <-> 面板联动）
        block.set("source", os.path.basename(path))  # 源文件名（资源监控面板显示）
        block.set("pca", pca)  # 主轴 / 方差 / 质心（面板 PCA 列 + 位姿计算基础）
        block.set("mesh", mesh)
        # 显示取数：经显示模块异步从内存读回（独立读取任务，不阻塞本作业）
        if display is not None:
            display.display_async(requester, block_name, "mesh")
        return mesh

    @staticmethod
    def _compute_pca(mesh: Any) -> dict | None:
        """顶点协方差 PCA：特征分解得主轴方向、各轴方差与质心。

        返回 {"center": 质心, "axes": [主轴方向...]（方差降序）,
        "values": [各轴方差...]（降序）}；退化网格（顶点不足等）返回 None。
        """
        try:
            import numpy as np

            vertices = np.asarray(mesh.vertices, dtype=np.float64)
            if vertices.shape[0] < 3:
                return None
            center = vertices.mean(axis=0)
            values, vectors = np.linalg.eigh(np.cov((vertices - center).T))
            order = np.argsort(values)[::-1]  # eigh 升序 -> 主成分在前
            return {
                "center": center.tolist(),
                "axes": vectors[:, order].T.tolist(),
                "values": values[order].tolist(),
            }
        except Exception:  # noqa: BLE001 — 退化网格 / 数值异常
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
                {"event": "stl_import_failed", "task_id": task_id, "ok": False}
            )

    def __repr__(self) -> str:
        return (
            f"StlImportModule(tp={'set' if self._tp is not None else 'none'}, "
            f"display={'set' if self._display is not None else 'none'}, "
            f"computation={'set' if self._computation is not None else 'none'})"
        )

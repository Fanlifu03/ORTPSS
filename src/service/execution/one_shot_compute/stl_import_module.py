"""STL 导入模块 (StlImportModule)。

服务层执行组件：把 STL 文件解析为网格数据并存入动态内存块。
属于执行模块，与「一次性计算（OneShotCompute）」协同：

- 经资源管理器分配动态内存块（核心层 DynamicMemoryManager）
- 在一次性计算（线程处理器）上用 trimesh 解析 STL 为网格
- 解析后的数据经内存写入模块写入动态内存块
  （线程处理器执行 + 动态内存管理器许可，版本号自增）
- 资源管理器 / 显示模块经内存读取模块从动态内存读回 STL 模型
  （线程处理器执行，用于监控 / 回传成果调度器显示）

对应架构关系：
- 服务管理器 -> STL 导入模块 : 调度（stl_import 信号）
- STL 导入模块 -> 一次性计算 : 解析 STL（trimesh）
- STL 导入模块 -> 资源管理器 : 分配内存块
- STL 导入模块 -> 内存写入模块 : 写入解析数据（经线程处理器 + 许可）
- 资源管理器 -> 内存读取模块 : 读取 STL 模型（经线程处理器）
- 显示模块 -> 内存读取模块 : 读取 STL 模型（经线程处理器）
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any


class StlImportModule:
    """STL 导入模块：解析 STL（trimesh）并存入动态内存块。"""

    def __init__(
        self,
        resource_manager: Any | None = None,
        memory_write_module: Any | None = None,
        display_module: Any | None = None,
        computation_module: Any | None = None,
        log_service: Callable[[dict], None] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._resource = resource_manager        # ResourceManager
        self._write = memory_write_module        # MemoryWriteModule
        self._display = display_module           # DisplayModule
        self._computation = computation_module   # ComputationModule（一次性计算）
        self._log_service = log_service

    def set_resource_manager(self, resource_manager: Any) -> None:
        """设置资源管理器。"""
        with self._lock:
            self._resource = resource_manager

    def set_memory_write_module(self, memory_write_module: Any) -> None:
        """设置内存写入模块。"""
        with self._lock:
            self._write = memory_write_module

    def set_display_module(self, display_module: Any) -> None:
        """设置显示模块。"""
        with self._lock:
            self._display = display_module

    def set_computation_module(self, computation_module: Any) -> None:
        """设置计算模块。"""
        with self._lock:
            self._computation = computation_module

    # ------------------------------------------------------------------
    # 导入（服务管理器调度）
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
        """导入 STL：分配动态内存块，并在一次性计算中异步解析、写入、显示。

        - 分配失败：经 on_error 回传错误；
        - 解析（trimesh）/ 写入 / 显示在计算模块（线程处理器）上异步执行，
          进度与错误分别经 on_progress / on_error 回传。
        """
        with self._lock:
            resource, computation = self._resource, self._computation
        if resource is None:
            self._fail(task_id, RuntimeError("resource manager not set"), on_error)
            return
        block = resource.allocate(requester, block_name)
        if block is None:
            self._fail(
                task_id, RuntimeError(f"allocate failed: {block_name}"), on_error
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
        """在服务层线程中：trimesh 解析 STL -> 写入动态内存 -> 读回显示。

        - trimesh 惰性导入（解析 STL / OBJ 等为网格）；
        - 解析后的网格经内存写入模块存入核心层动态内存块
          （线程处理器执行 + 动态内存管理器许可，版本号自增）；
        - 显示模块经内存读取模块从动态内存读回 STL 模型，
          回传成果调度器 -> 输出交互器 -> 3D 视口。
        """
        import trimesh

        mesh = trimesh.load(path)  # trimesh.Trimesh（顶点 + 面片）
        if isinstance(mesh, trimesh.Scene):
            # 多几何体场景：合并为单个网格后存储
            geoms = list(mesh.geometry.values())
            mesh = (
                trimesh.util.concatenate(geoms) if len(geoms) > 1 else geoms[0]
            )
        self._write.write(requester, block_name, "mesh", mesh)
        self._display.display(requester, block_name, "mesh", default=None)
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
                {"event": "stl_import_failed", "task_id": task_id, "ok": False}
            )

    def __repr__(self) -> str:
        with self._lock:
            return (
                f"StlImportModule(resource={'set' if self._resource else 'none'}, "
                f"write={'set' if self._write else 'none'}, "
                f"display={'set' if self._display else 'none'}, "
                f"computation={'set' if self._computation else 'none'})"
            )

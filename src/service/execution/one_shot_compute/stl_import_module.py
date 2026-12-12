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
import hashlib
import io
import tempfile
import threading
from pathlib import Path
from collections.abc import Callable
from concurrent.futures import Future
from time import perf_counter
from typing import Any

from core.contracts.model_messages import ModelDisplayNotice, ModelUpdated
from core.contracts.workpiece_geometry import initialize_geometry


def block_name_for(path: str) -> str:
    """Derive a stable, collision-resistant block name from the full path."""
    canonical = os.path.normcase(str(Path(path).expanduser().resolve(strict=False)))
    stem = Path(canonical).stem
    safe_stem = "".join(char if char.isalnum() or char in "-_" else "_" for char in stem).strip("_") or "model"
    digest = hashlib.sha256(canonical.encode("utf-8", errors="surrogatepass")).hexdigest()[:16]
    return f"stl_{safe_stem[:48]}_{digest}"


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
        begin_commit: Callable[[], None] | None = None,
        *,
        check_cancelled: Callable[[], None] | None = None,
        content_history: Any | None = None,
        pose_operation_id: str | None = None,
        allow_loss: bool = False,
        expected_frame: str | None = None,
        expected_version: int | None = None,
        on_pose_commit: Callable[[dict], None] | None = None,
        expected_source_sha256: str | None = None,
        display_session: str | None = None,
        on_prepare_publication: Callable[[Any], None] | None = None,
    ) -> Future | None:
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
        future = computation.run_oneshot(
            requester,
            task_id,
            self._import_job,
            requester,
            path,
            block_name,
            begin_commit,
            check_cancelled,
            content_history,
            pose_operation_id,
            allow_loss,
            expected_frame,
            expected_version,
            on_pose_commit,
            expected_source_sha256,
            display_session,
            on_prepare_publication,
            on_progress=on_progress,
            on_error=on_error,
            inject_progress=True,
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
        return future

    # ------------------------------------------------------------------
    # 内部：导入任务（一次性计算，在线程处理器上执行）
    # ------------------------------------------------------------------

    def _import_job(
        self, requester: str, path: str, block_name: str,
        begin_commit: Callable[[], None] | None = None,
        check_cancelled: Callable[[], None] | None = None,
        content_history: Any | None = None,
        pose_operation_id: str | None = None,
        allow_loss: bool = False,
        expected_frame: str | None = None,
        expected_version: int | None = None,
        on_pose_commit: Callable[[dict], None] | None = None,
        expected_source_sha256: str | None = None,
        display_session: str | None = None,
        on_prepare_publication: Callable[[Any], None] | None = None,
        *, report_progress: Callable[[float], None] | None = None,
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
        from uuid import uuid4

        import trimesh

        from .binary_stl import load_large_binary_stl
        from .pca_lib import compute_pca

        binary_read_weight = 0.25
        parse_end = 0.98
        pca_end = 0.99
        last_progress = 0.0

        def advance(
            progress: float, *, minimum_step: float = 0.01, milestone: bool = False,
        ) -> None:
            nonlocal last_progress
            if check_cancelled is not None:
                check_cancelled()
            progress = max(last_progress, min(0.99, float(progress)))
            if progress <= last_progress or (not milestone and progress - last_progress < minimum_step):
                return
            last_progress = progress
            if report_progress is not None:
                report_progress(progress)

        with self._lock:
            manager = self._dyn_mgr
        target = manager.get_block(block_name)
        if target is None:
            raise KeyError(f"dynamic memory block not found: {block_name!r}")
        input_version = target.version
        start = perf_counter()
        input_sha256 = None
        chunked_binary = False
        source_path = Path(path)
        initial_stat = source_path.stat()
        mesh = None
        if source_path.suffix.lower() == ".stl":
            small_stl_limit = 64 * 1024 * 1024
            if initial_stat.st_size <= small_stl_limit:
                with source_path.open("rb") as stream:
                    data = stream.read(small_stl_limit + 1)
                if len(data) <= small_stl_limit:
                    input_sha256 = hashlib.sha256(data).hexdigest()
                    mesh = trimesh.load(io.BytesIO(data), file_type="stl")
                del data
            if mesh is None:
                stream_digest = hashlib.sha256()
                mesh = load_large_binary_stl(
                    source_path, digest=stream_digest,
                    on_progress=lambda fraction: advance(binary_read_weight * fraction, milestone=fraction == 1.0),
                )
                chunked_binary = mesh is not None
                if chunked_binary:
                    input_sha256 = stream_digest.hexdigest()
        if mesh is None:
            if source_path.suffix.lower() == ".stl":
                snapshot_digest = hashlib.sha256()
                total_size = source_path.stat().st_size
                copied = 0
                with source_path.open("rb") as source, tempfile.TemporaryFile("w+b") as snapshot:
                    while True:
                        if check_cancelled is not None:
                            check_cancelled()
                        chunk = source.read(1024 * 1024)
                        if not chunk:
                            break
                        snapshot.write(chunk)
                        snapshot_digest.update(chunk)
                        copied += len(chunk)
                        if total_size:
                            advance(binary_read_weight * min(1.0, copied / total_size))
                    snapshot.seek(0)
                    mesh = trimesh.load(snapshot, file_type="stl")
                input_sha256 = snapshot_digest.hexdigest()
            else:
                mesh = trimesh.load(path)
        if isinstance(mesh, trimesh.Scene):
            # 多几何体场景：合并为单个网格后存储
            geoms = list(mesh.geometry.values())
            mesh = (
                trimesh.util.concatenate(geoms) if len(geoms) > 1 else geoms[0]
            )
        advance(parse_end, milestone=True)
        if expected_source_sha256 is not None and expected_source_sha256 != input_sha256:
            raise ValueError("STL 源文件在确认后已变化，当前模型已保留，请重新选择文件")
        parsed = perf_counter()
        pca = compute_pca(
            mesh,
            on_progress=lambda fraction: advance(
                parse_end + (pca_end - parse_end) * fraction, minimum_step=0.002,
            ),
        )
        advance(pca_end, milestone=True)
        pca_done = perf_counter()
        # 处理结果落地：写入前校验许可（第二道闸门），经线程处理器直写
        with self._lock:
            tp, dyn_mgr, display = self._tp, self._dyn_mgr, self._display
        if tp is None or not tp.has_permit(requester):
            raise PermissionError(f"no permit for requester: {requester!r}")
        block = dyn_mgr.get_block(block_name)
        if block is None:
            raise KeyError(f"dynamic memory block not found: {block_name!r}")
        if begin_commit is not None:
            begin_commit()
        source = os.path.basename(path)
        mesh.metadata["source"] = source  # 展示名；身份由 block 提供
        mesh.metadata["block"] = block_name  # 所属块（联动 pca 请求定位）
        mesh.metadata["source_path"] = str(source_path.resolve())
        mesh.metadata["source_file_stamp"] = (initial_stat.st_size, initial_stat.st_mtime_ns)
        if input_sha256 is not None:
            mesh.metadata["source_sha256"] = input_sha256
        if block is not target:
            raise RuntimeError("模型内存块已被替换")
        workpiece_frame_id = str(uuid4())
        initialize_geometry(mesh, workpiece_frame_id)
        model_data = {"source": source, "pca": pca, "mesh": mesh,
                      "workpiece_frame_id": workpiece_frame_id}
        notice = None
        if content_history is not None and pose_operation_id:
            receipt = content_history.commit_import(
                pose_operation_id, block, input_version, model_data,
                allow_loss=allow_loss, expected_frame=expected_frame,
                expected_version=expected_version, on_commit=on_pose_commit,
                session=display_session, on_prepare=on_prepare_publication,
            )
            version = receipt["version"]
            if "display" in receipt:
                notice = ModelDisplayNotice.from_data(receipt["display"])
        else:
            version = block.set_if_version(input_version, model_data)
            if version is None:
                raise RuntimeError("导入期间模型版本已变化，请重试")
        if self._log_service is not None:
            self._log_service({
                "event": "stl_import_geometry", "block": block_name, "version": version,
                "chunked_binary": chunked_binary, "vertices": len(mesh.vertices),
                "faces": len(mesh.faces) if isinstance(mesh, trimesh.Trimesh) else None,
                "source_sha256": input_sha256,
                "history_mode": "automatic" if notice is not None else "fixed" if pose_operation_id else "ordinary",
                "parse_end_ns": round(parsed * 1_000_000_000),
                "pca_end_ns": round(pca_done * 1_000_000_000),
                "parse_ms": round((parsed - start) * 1000, 1),
                "pca_ms": round((pca_done - parsed) * 1000, 1),
            })
        result = notice or ModelUpdated(block_name, source, version, mesh,
                                        workpiece_frame_id=workpiece_frame_id, source_path=mesh.metadata["source_path"])
        if display is not None:
            display.dispatch_result(result)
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
        return (
            f"StlImportModule(tp={'set' if self._tp is not None else 'none'}, "
            f"display={'set' if self._display is not None else 'none'}, "
            f"computation={'set' if self._computation is not None else 'none'})"
        )

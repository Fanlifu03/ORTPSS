"""服务管理器 (ServiceManager)。

服务层对外唯一总入口：
- 接收业务层（服务调度器）的信号 / 取消信号
- 调度内存访问模块与执行模块
- 直接管理线程处理器
- 向核心区外部动态内存管理器发送任务，接收任务管理情况
- 注册调度授权（核心区内存管理器：调度信号 / 允许发送）
- 进度 / 错误回传业务层
- 日志事件（横切关注点）

对应架构关系：
- 业务调度器（服务调度器）-> 服务管理器 : 信号 / 取消信号
- 服务管理器 -> 内存访问模块 : 调度
- 服务管理器 -> 执行模块 : 调动 / 管理、取消信号
- 执行模块 -> 服务管理器 : 进度 / 错误
- 服务管理器 -> 线程处理器 : 管理
- 服务管理器 -> 外部动态内存管理器 : 发送任务
- 外部动态内存管理器 -> 服务管理器 : 返回任务管理情况
"""

from __future__ import annotations

import threading
from functools import partial
from copy import deepcopy
from collections.abc import Callable
from concurrent.futures import CancelledError, Future
from typing import Any

from core.contracts.ui_messages import ResourceSnapshot, TaskEvent
from core.contracts.model_messages import PcaUpdated, SurfaceProjectionUpdated

from .task_registry import TaskSpec, build_task_specs
from .execution.network_hardware_comm import NetworkHardwareComm
from .execution.one_shot_compute.computation_module import ComputationModule
from .execution.one_shot_compute.model_transform_module import ModelTransformModule
from .execution.one_shot_compute.stl_import_module import StlImportModule, block_name_for
from .execution.simulation_step import SimulationStep
from .execution.thread_processor import ThreadProcessor
from .memory_access.display_module import DisplayModule
from .memory_access.memory_read_module import MemoryReadModule
from .memory_access.memory_write_module import MemoryWriteModule
from .memory_access.resource_manager import ResourceManager

_ACTIVE = {"queued", "running", "cancelling"}
_TERMINAL_TASK_LIMIT = 256


class StaleProjectionMesh(RuntimeError):
    def __init__(self) -> None:
        super().__init__("工件实例或网格版本已变化。请为当前网格载入匹配的照片和相机配置。")


class ServiceManager:
    """服务管理器：服务层对外唯一总入口。"""

    def __init__(
        self,
        memory_manager: Any | None = None,
        log_service: Callable[[dict], None] | None = None,
        max_workers: int | None = None,
        handler_overrides: dict[str, Callable[..., Any]] | None = None,
        task_specs: dict[str, TaskSpec] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._memory_manager = memory_manager     # 核心区 MemoryManager
        self._requester = "service_manager"       # 服务层请求者标识
        self._log_service = log_service
        # Copy registrations per instance so callers can replace handlers without
        # mutating shared defaults or another ServiceManager's routing table.
        self._handler_overrides = dict(handler_overrides or {})
        self._task_spec_overrides = dict(task_specs or {})

        dyn_mgr = memory_manager.dynamic_memory if memory_manager is not None else None

        # 线程处理器（服务管理器直接管理）
        self._thread_processor = ThreadProcessor(
            dynamic_memory_manager=dyn_mgr,
            max_workers=max_workers,
            log_service=log_service,
        )
        # 内存访问模块
        self._read = MemoryReadModule(
            thread_processor=self._thread_processor,
            dynamic_memory_manager=dyn_mgr,
            log_service=log_service,
        )
        self._write = MemoryWriteModule(
            thread_processor=self._thread_processor,
            dynamic_memory_manager=dyn_mgr,
            log_service=log_service,
        )
        self._resource = ResourceManager(
            memory_read_module=self._read,
            dynamic_memory_manager=dyn_mgr,
            requester=self._requester,
            log_service=log_service,
        )
        self._display = DisplayModule(
            memory_read_module=self._read,
            log_service=log_service,
        )
        # 执行模块
        self._computation = ComputationModule(
            thread_processor=self._thread_processor,
            log_service=log_service,
        )
        self._simulation = SimulationStep(
            thread_processor=self._thread_processor,
            log_service=log_service,
        )
        self._comm = NetworkHardwareComm(
            thread_processor=self._thread_processor,
            log_service=log_service,
        )
        # STL 导入模块（执行模块：线程处理器直写动态内存 + 显示回传；
        # 块分配由本管理器经外部动态内存管理器任务化下发，不经资源管理器）
        self._stl_import = StlImportModule(
            thread_processor=self._thread_processor,
            dynamic_memory_manager=dyn_mgr,
            display_module=self._display,
            computation_module=self._computation,
            log_service=log_service,
        )
        # 模型位姿模块（执行模块：单任务读-变-写 + 重算 PCA + 重渲染）
        self._model_transform = ModelTransformModule(
            thread_processor=self._thread_processor,
            dynamic_memory_manager=dyn_mgr,
            display_module=self._display,
            computation_module=self._computation,
            log_service=log_service,
        )

        # 任务登记与协作式取消
        self._tasks: dict[str, dict[str, Any]] = {}
        self._cancel_flags: set[str] = set()
        self._task_event: Callable[[TaskEvent], None] | None = None
        self._task_sequence = 0
        self._resource_revision = 0
        self._releasing: set[str] = set()
        self._submitted_config: dict[str, Any] = {}
        # 进度 / 错误回传（-> 业务层）
        self._progress_callbacks: list[Callable[[str, float], None]] = []
        self._error_callbacks: list[Callable[[str, BaseException], None]] = []

        # 外部动态内存管理器 -> 服务管理器（返回任务管理情况）
        if memory_manager is not None and memory_manager.external is not None:
            memory_manager.external.set_result_callback(self._on_external_result)
        self._task_registry = build_task_specs(self, self._handler_overrides, self._task_spec_overrides)

    # ------------------------------------------------------------------
    # 子模块访问
    # ------------------------------------------------------------------

    @property
    def requester(self) -> str:
        """服务层请求者标识。"""
        return self._requester

    @property
    def thread_processor(self) -> ThreadProcessor:
        """线程处理器。"""
        return self._thread_processor

    @property
    def read(self) -> MemoryReadModule:
        """内存读取模块。"""
        return self._read

    @property
    def write(self) -> MemoryWriteModule:
        """内存写入模块。"""
        return self._write

    @property
    def resource(self) -> ResourceManager:
        """资源管理器。"""
        return self._resource

    @property
    def display(self) -> DisplayModule:
        """显示模块。"""
        return self._display

    @property
    def stl_import(self) -> StlImportModule:
        """STL 导入模块。"""
        return self._stl_import

    @property
    def computation(self) -> ComputationModule:
        """计算模块。"""
        return self._computation

    @property
    def simulation(self) -> SimulationStep:
        """周期仿真步进。"""
        return self._simulation

    @property
    def comm(self) -> NetworkHardwareComm:
        """网络 / 硬件通信模块。"""
        return self._comm

    # ------------------------------------------------------------------
    # 生命周期（应用装配层调用）
    # ------------------------------------------------------------------

    def start(self) -> None:
        """启动服务层：注册调度授权、申请内存许可并启动线程处理器。"""
        if self._memory_manager is not None:
            self._memory_manager.receive_schedule(self._requester)
            # 申请动态内存读写许可（线程处理器 -> 动态内存管理器）
            self._thread_processor.request_permit(self._requester)
        self._thread_processor.start()
        self._log("service_start", True)

    def stop(self, wait: bool = True) -> None:
        """停止服务层：停止仿真与线程处理器，撤销调度授权与内存许可。"""
        self._simulation.stop()
        self._thread_processor.stop(wait=wait)
        if self._memory_manager is not None:
            self._memory_manager.revoke_schedule(self._requester)
            self._thread_processor.revoke_permit(self._requester)
        self._log("service_stop", True)

    @property
    def scheduled(self) -> bool:
        """是否已获核心区调度授权（允许发送）。"""
        if self._memory_manager is None:
            return True
        return self._memory_manager.allow_send(self._requester)

    # ------------------------------------------------------------------
    # 业务层接口：信号 / 取消信号
    # ------------------------------------------------------------------

    def receive_signal(self, task_id: str, kind: str, **params: Any) -> bool:
        """接收业务层信号，按类型调度到对应模块。

        Accepted task kinds are defined by the injected task registry.
        """
        request_context = params.pop("request_context", None)
        if not self.scheduled:
            return False
        spec = self._task_specs().get(kind)
        if spec is None:
            self._report_error(task_id, ValueError(f"unknown signal kind: {kind!r}"))
            return False
        handler = spec.handler
        if spec.execution_mode == "long":
            return self._submit_long_task(task_id, kind, handler, params, request_context)
        if spec.execution_mode == "direct":
            try:
                handler(task_id, **params)
                return True
            except Exception as exc:
                self._notify_error(task_id, exc)
                return False
        with self._lock:
            if self._tasks.get(task_id, {}).get("status") in _ACTIVE:
                return False
            block = spec.resolve_block(params) if spec.block_policy != "none" else None
            if block and self._block_busy(block):
                return False
            self._tasks[task_id] = {
                "kind": kind, "params": params, "status": "running", "block_name": block,
                "request_context": dict(request_context or {}),
            }
            self._resource_revision += 1
        try:
            result = handler(task_id, **params)
            with self._lock:
                expected_task = self._tasks.get(task_id)
            if isinstance(result, Future):
                with self._lock:
                    task = self._tasks.get(task_id)
                    if task is expected_task and task is not None:
                        task["future"] = result
                result.add_done_callback(lambda done: self._short_task_done(task_id, done, expected_task))
            else:
                self._finish_short_task(task_id, None, expected_task)
        except Exception as e:  # noqa: BLE001
            self._finish_short_task(task_id, e, expected_task if "expected_task" in locals() else None)
            return False
        return True

    def _short_task_done(self, task_id: str, future: Future, expected_task: dict | None = None) -> None:
        try:
            future.result()
        except BaseException as exc:
            self._finish_short_task(task_id, exc, expected_task)
        else:
            self._finish_short_task(task_id, None, expected_task)

    def _finish_short_task(self, task_id: str, error: BaseException | None, expected_task: dict | None = None) -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None or (expected_task is not None and task is not expected_task) or task.get("status") not in _ACTIVE:
                return
            task.pop("future", None)
            task["status"] = "failed" if error else "succeeded"
            if error is not None:
                task["error"] = str(error)
            self._resource_revision += 1
        if error is not None:
            self._notify_error(task_id, error)
        self._prune_tasks()
        if self._task_specs().get(task["kind"], TaskSpec(lambda: None)).monitor_after:
            self._handle_resource_monitor(task_id)

    def cancel_signal(self, task_id: str) -> bool:
        """Cancel queued work or request cancellation before the commit boundary."""
        with self._lock:
            task = self._tasks.get(task_id)
            if (
                not task or self._task_specs().get(task["kind"], TaskSpec(lambda: None)).execution_mode != "long"
                or task["status"] not in {"queued", "running"} or task.get("committing")
            ):
                return False
            self._cancel_flags.add(task_id)
            task["status"] = "cancelling"
            event = self._task_snapshot(task_id, task)
            future = task.get("future")
        self._publish_task(event)
        if future is not None:
            future.cancel()
        self._log("cancel", True)
        return True

    def is_cancelled(self, task_id: str) -> bool:
        """判断任务是否已收到取消信号。"""
        with self._lock:
            return (
                task_id in self._cancel_flags
                or self._tasks.get(task_id, {}).get("status") == "cancelled"
            )

    def set_task_event_callback(self, callback: Callable[[TaskEvent], None]) -> None:
        self._task_event = callback

    def _task_snapshot(self, task_id: str, task: dict) -> TaskEvent:
        self._task_sequence += 1
        context = task.get("request_context") or {}
        return TaskEvent(
            context.get("request_id", task_id), task_id, context.get("project_id"),
            context.get("ui_generation", 0), context.get("input_version"),
            self._task_sequence, task["status"],
            progress=task.get("progress"),
            diagnostics={
                "action_id": self._task_specs()[task["kind"]].action_id,
                "message": task.get("message", ""),
                "block": task.get("block_name"),
                "cancellable": task["status"] in {"queued", "running"} and not task.get("committing"),
                **({"reason_code": task["reason_code"]} if "reason_code" in task else {}),
                **task.get("pose_history", {}),
            },
        )

    def _publish_task(self, event: TaskEvent) -> None:
        if self._task_event is not None:
            self._task_event(event)

    def _block_busy(self, block_name: str) -> bool:
        return block_name in self._releasing or any(
            task.get("block_name") == block_name and task["status"] in _ACTIVE
            for task in self._tasks.values()
        )

    def _submit_long_task(self, task_id, kind, handler, params, context=None) -> bool:
        with self._lock:
            if self._tasks.get(task_id, {}).get("status") in _ACTIVE:
                return False
            spec = self._task_specs()[kind]
            block_name = spec.resolve_block(params)
            busy = bool(block_name and self._block_busy(block_name))
            if busy:
                return False
            task = {
                "kind": kind, "params": params, "block_name": block_name,
                "status": "queued", "message": "", "request_context": dict(context or {}),
            }
            self._tasks[task_id] = task
            self._resource_revision += 1
            event = self._task_snapshot(task_id, task)
        self._publish_task(event)
        try:
            future = handler(task_id, **params)
            if future is None:
                raise RuntimeError("任务未能提交")
            if not all(callable(getattr(future, name, None)) for name in ("add_done_callback", "result", "cancel")):
                raise TypeError("长任务处理器必须返回 Future 兼容对象")
            with self._lock:
                current = self._tasks.get(task_id)
                if current is not task:
                    return True
                task["future"] = future
                cancel_pending = task["status"] == "cancelling"
            future.add_done_callback(lambda result: self._long_task_done(task_id, result, task))
            if cancel_pending:
                future.cancel()
        except Exception as exc:
            self._finish_long_task(task_id, exc, task)
            # Admission was published; report setup failure through the task.
            return True
        return True

    def _report_long_task_progress(self, task_id: str, progress: float) -> None:
        with self._lock:
            task = self._tasks[task_id]
            if task["status"] == "cancelling":
                if progress == 0:
                    raise CancelledError()
                return
            task["status"] = "running"
            task["progress"] = progress
            self._resource_revision += 1
            event = self._task_snapshot(task_id, task)
        self._publish_task(event)
        self._report_progress(task_id, progress)

    def _begin_commit(self, task_id: str) -> None:
        with self._lock:
            task = self._tasks[task_id]
            if task["status"] == "cancelling":
                raise CancelledError()
            task["committing"] = True
            event = self._task_snapshot(task_id, task)
        self._publish_task(event)

    def _long_task_done(self, task_id: str, future: Future, expected_task: dict | None = None) -> None:
        try:
            future.result()
        except BaseException as exc:
            self._finish_long_task(task_id, exc, expected_task)
        else:
            self._finish_long_task(task_id, None, expected_task)

    def _finish_long_task(self, task_id: str, error: BaseException | None, expected_task: dict | None = None) -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None or (expected_task is not None and task is not expected_task) or task.get("status") not in _ACTIVE:
                return
            cancelled = task["status"] == "cancelling" or isinstance(error, CancelledError)
            status = "cancelled" if cancelled else "failed" if error is not None else "succeeded"
            if task.pop("allocated_here", False) and status != "succeeded":
                self._memory_manager.dynamic_memory.deallocate(task["block_name"])
                self._resource_revision += 1
            task.pop("future", None)
            self._cancel_flags.discard(task_id)
            task["status"] = status
            self._resource_revision += 1
            task_spec = self._task_specs().get(task["kind"])
            if task_spec is not None and task_spec.clear_params:
                task["params"] = {}
            if error is not None and not cancelled:
                task["message"] = str(error)
                task["error"] = str(error)
                if isinstance(error, StaleProjectionMesh):
                    task["reason_code"] = "stale_mesh"
            if task_spec is not None and task_spec.pose_state and task.get("block_name"):
                task["pose_history"] = self._model_transform.history_flags(task["block_name"])
            event = self._task_snapshot(task_id, task)
        if status == "failed":
            self._notify_error(task_id, error)
        self._publish_task(event)
        self._prune_tasks()

    def _prune_tasks(self) -> None:
        with self._lock:
            terminal = [key for key, value in self._tasks.items() if value.get("status") not in _ACTIVE]
            excess = len(terminal) - _TERMINAL_TASK_LIMIT
            for key in terminal[:max(0, excess)]:
                self._tasks.pop(key, None)

    # ------------------------------------------------------------------
    # 信号分发（服务管理器 -> 内存访问模块 / 执行模块）
    # ------------------------------------------------------------------

    def _task_specs(self) -> dict[str, TaskSpec]:
        return self._task_registry

    def _handlers(self) -> dict[str, Callable[..., None]]:
        """Compatibility view of the injected task registry."""
        return {kind: spec.handler for kind, spec in self._task_specs().items()}

    def _handle_compute(
        self,
        task_id: str,
        fn: Callable[..., Any],
        args: tuple = (),
        kwargs: dict | None = None,
    ) -> Future:
        """调度一次性计算（执行模块）。"""
        job = partial(fn, *(args or ()), **(kwargs or {}))
        return self._computation.run_oneshot(
            self._requester,
            task_id,
            job,
            on_progress=self._report_long_task_progress,
        )

    def _handle_stl_import(
        self, task_id: str, path: str, block_name: str | None = None
    ) -> Future | None:
        """导入 STL：分配（任务化）+ 调度解析作业（执行模块）。

        块分配由服务管理器经外部动态内存管理器任务化下发
        （receive_task：登记任务 + 同步建块，分配完成有状态可查）；
        每个导入文件使用独立块（按文件名推导），支持多模型共存；
        解析 / 写入 / 显示回传由 STL 导入模块在计算模块
        （线程处理器）上异步执行，处理结果直接落地动态内存（经许可）。
        """
        block = block_name or block_name_for(path)
        ext = self._memory_manager.external if self._memory_manager is not None else None
        dyn = self._memory_manager.dynamic_memory if self._memory_manager is not None else None
        if dyn is None or ext is None:
            raise RuntimeError("动态内存管理器不可用")
        if dyn.get_block(block) is None:
            if not ext.receive_task(task_id, block):
                raise RuntimeError(f"分配内存块失败：{block}")
            with self._lock:
                self._tasks[task_id]["allocated_here"] = True
                self._resource_revision += 1

        def check_cancelled() -> None:
            if self.is_cancelled(task_id):
                raise CancelledError()

        return self._stl_import.run(
            self._requester,
            task_id,
            path,
            block_name=block,
            on_progress=self._report_long_task_progress,
            begin_commit=lambda: self._begin_commit(task_id),
            check_cancelled=check_cancelled,
        )

    def _handle_simulation_start(
        self,
        task_id: str,
        interval: float | None = None,
        step_fn: Callable[[float, float], Any] | None = None,
    ) -> None:
        """启动周期仿真（执行模块）。"""
        self._simulation.start(interval=interval, step_fn=step_fn)
        with self._lock:
            task = self._tasks.get(task_id)
            if task is not None:
                task["status"] = "running"

    def _handle_simulation_stop(self, task_id: str) -> None:
        """停止周期仿真（执行模块）。"""
        self._simulation.stop()

    def _handle_simulation_step(self, task_id: str) -> None:
        """手动步进一步（执行模块）。"""
        self._simulation.step_once()

    def _handle_comm_send(self, task_id: str, data: Any) -> None:
        """发送外部数据（执行模块 / 通信模块）。"""
        self._comm.send(self._requester, data)

    def _handle_allocate(self, task_id: str, block_name: str) -> None:
        """分配动态内存块：经外部动态内存管理器发送任务（核心区）。"""
        ext = self._memory_manager.external if self._memory_manager is not None else None
        if ext is not None:
            ok = ext.receive_task(task_id, block_name)
            status = ext.task_status(task_id) if ok else None
            if status != "allocated":
                raise RuntimeError(f"allocate failed: {block_name}")
            with self._lock:
                task = self._tasks.get(task_id)
                if task is not None:
                    task["result"] = {"block": block_name}
        else:
            raise RuntimeError("external dynamic memory manager not set")

    def _handle_read(
        self,
        task_id: str,
        block_name: str,
        path: str,
        default: Any = None,
        callback: Callable[[Any], None] | None = None,
    ) -> None:
        """读取动态内存（内存访问模块 / 内存读取模块）。"""
        return self._read.read_async(
            self._requester, block_name, path, callback=callback, default=default
        )

    def _handle_write(
        self, task_id: str, block_name: str, path: str, value: Any
    ) -> None:
        """写入动态内存（内存访问模块 / 内存写入模块）。"""
        return self._write.write_async(self._requester, block_name, path, value)

    def _handle_display(
        self,
        task_id: str,
        block_name: str,
        path: str,
        default: Any = None,
        pca_request: int | None = None,
    ) -> None:
        """显示取数（内存访问模块 / 显示模块，非阻塞——结果沿成果通路回传）。"""
        if pca_request is not None and path == "pca":
            dyn = self._memory_manager.dynamic_memory
            block = dyn.get_block(block_name)
            if block is None:
                return

            def read_pca():
                version, values = block.snapshot(("pca",))
                if dyn.get_block(block_name) is block:
                    self._display.dispatch_result(PcaUpdated(
                        block=block_name, request=pca_request, pca=values["pca"], version=version,
                    ))

            return self._thread_processor.submit_control(read_pca)
        else:
            return self._display.display_async(self._requester, block_name, path, default=default)

    def _handle_resource_monitor(self, task_id: str) -> None:
        """Publish a metadata-only diagnostic snapshot through the result pipeline."""
        with self._lock:
            rows = self._resource.diagnostics()
            for row in rows:
                row["busy"] = self._block_busy(row["block"])
                flags = self._model_transform.history_flags(row["block"])
                same_version = flags["version"] == row["version"]
                row["can_undo"] = same_version and flags["can_undo"]
                row["can_redo"] = same_version and flags["can_redo"]
            snapshot = ResourceSnapshot(self._resource_revision, rows)
        self._display.dispatch_result(snapshot)

    def _handle_resource_release(
        self, task_id: str, block_name: str, on_result: Callable[[bool, str, int], None],
    ) -> None:
        """Reserve the block until the release result has been handed to the caller."""
        with self._lock:
            busy = self._block_busy(block_name)
            if not busy:
                self._releasing.add(block_name)
            revision = self._resource_revision
        if busy:
            on_result(False, "资源正在使用，请等当前任务结束后重试。", revision)
            return

        def release() -> None:
            try:
                with self._lock:
                    try:
                        dyn = self._memory_manager.dynamic_memory if self._memory_manager else None
                        released = dyn is not None and dyn.deallocate(block_name)
                        if released:
                            self._resource_revision += 1
                        message = "已释放所选资源。" if released else "所选资源已不存在。"
                    except Exception as exc:
                        released, message = False, f"资源释放失败：{exc}"
                    revision = self._resource_revision
                on_result(released, message, revision)
            finally:
                with self._lock:
                    self._releasing.discard(block_name)

        try:
            self._thread_processor.submit_control(release)
        except Exception:
            with self._lock:
                self._releasing.discard(block_name)
            raise

    def _handle_model_transform(
        self,
        task_id: str,
        block_name: str = "stl_models",
        matrix: list[float] | None = None,
        history_action: str | None = None,
    ) -> Future | None:
        """模型位姿变换（执行模块 / 模型位姿模块）：单任务读-变-写 + 重算 PCA + 重渲染。"""
        if history_action is None and (matrix is None or len(matrix) != 16):
            raise ValueError("model_transform requires a 16-element matrix")
        return self._model_transform.run(
            self._requester,
            task_id,
            block_name,
            [float(v) for v in matrix] if matrix is not None else None,
            on_progress=self._report_long_task_progress,
            begin_commit=lambda: self._begin_commit(task_id),
            history_action=history_action,
        )

    def _handle_surface_projection(
        self, task_id: str, block_name: str, mesh_revision: int, workpiece_frame_id: str, scene: dict,
    ) -> Future:
        manager = self._memory_manager.dynamic_memory if self._memory_manager is not None else None
        if manager is None:
            raise RuntimeError("动态内存管理器不可用。")
        if type(mesh_revision) is not int or mesh_revision < 1 or not workpiece_frame_id:
            raise ValueError("贴面任务必须绑定工件实例和网格版本。")
        block = manager.get_block(block_name)
        if block is None:
            raise StaleProjectionMesh()
        with manager.guard_block_version(block_name, block, mesh_revision) as current:
            if not current or block.get("workpiece_frame_id") != workpiece_frame_id:
                raise StaleProjectionMesh()
        with self._lock:
            context = self._tasks[task_id]["request_context"]

        def check_cancelled() -> None:
            if self.is_cancelled(task_id):
                raise CancelledError()

        def project() -> None:
            from .execution.one_shot_compute.surface_projection import project_scene

            if not self._thread_processor.has_permit(self._requester):
                raise PermissionError("贴面任务没有工件读取许可。")
            check_cancelled()
            with manager.guard_block_version(block_name, block, mesh_revision) as current:
                if not current or block.get("workpiece_frame_id") != workpiece_frame_id:
                    raise StaleProjectionMesh()
                mesh = block.get("mesh")
            if mesh is None:
                raise ValueError("工件缺少完整三角网格。")
            try:
                result = project_scene(
                    mesh.vertices, mesh.faces, scene, mesh_revision=mesh_revision, check_cancelled=check_cancelled,
                )
            except ValueError as error:
                if error.args == ("stale_mesh",):
                    raise StaleProjectionMesh() from error
                raise
            message = SurfaceProjectionUpdated(
                context.get("request_id", task_id), task_id, context.get("project_id"),
                context.get("ui_generation", 0), block_name, mesh_revision, workpiece_frame_id, result,
            )
            self._begin_commit(task_id)
            with self._lock, manager.guard_block_version(block_name, block, mesh_revision) as current:
                if not current or block.get("workpiece_frame_id") != workpiece_frame_id:
                    raise StaleProjectionMesh()
                self._display.dispatch_result(message)

        return self._computation.run_oneshot(
            self._requester, task_id, project, on_progress=self._report_long_task_progress,
        )

    def _handle_config_apply(self, task_id: str, config: dict) -> None:
        """Record an isolated submitted configuration snapshot.

        No configuration schema or execution consumer is defined at this layer.
        """
        with self._lock:
            current_task = self._tasks.get(task_id)
            current_params = dict(current_task.get("params", {})) if current_task is not None else None
        submitted = deepcopy(config)
        params_snapshot = {**deepcopy(current_params), "config": deepcopy(submitted)} if current_params is not None else None
        result_config = deepcopy(submitted)
        with self._lock:
            self._submitted_config = submitted
            task = self._tasks.get(task_id)
            if task is current_task and task is not None:
                task["params"] = params_snapshot
                task["result"] = {"config": result_config}
        self._log("config_apply", True)

    # ------------------------------------------------------------------
    # 进度 / 错误回传（执行模块 -> 服务管理器 -> 业务层）
    # ------------------------------------------------------------------

    def set_progress_callback(self, callback: Callable[[str, float], None]) -> None:
        """设置进度回传回调（业务层订阅）：callback(task_id, progress)。"""
        with self._lock:
            self._progress_callbacks.append(callback)

    def set_error_callback(
        self, callback: Callable[[str, BaseException], None]
    ) -> None:
        """设置错误回传回调（业务层订阅）：callback(task_id, error)。"""
        with self._lock:
            self._error_callbacks.append(callback)

    def _report_progress(self, task_id: str, progress: float) -> None:
        """回传进度。"""
        with self._lock:
            task = self._tasks.get(task_id)
            if task is not None:
                task["progress"] = progress
            callbacks = list(self._progress_callbacks)
        for cb in callbacks:
            cb(task_id, progress)

    def _report_error(self, task_id: str, error: BaseException) -> None:
        """回传错误。"""
        with self._lock:
            task = self._tasks.get(task_id)
            if task is not None:
                task["status"] = "error"
                task["error"] = error
        self._notify_error(task_id, error)

    def _notify_error(self, task_id: str, error: BaseException) -> None:
        with self._lock:
            callbacks = list(self._error_callbacks)
        for cb in callbacks:
            cb(task_id, error)

    # ------------------------------------------------------------------
    # 外部动态内存管理器 -> 服务管理器（返回任务管理情况）
    # ------------------------------------------------------------------

    def _on_external_result(self, result: Any) -> None:
        """接收外部动态内存管理器返回的任务管理情况。"""
        if isinstance(result, dict) and "task" in result:
            task_id = result["task"]
            with self._lock:
                task = self._tasks.get(task_id)
                if task is not None and self._task_specs().get(task["kind"], TaskSpec(lambda: None)).execution_mode != "long":
                    task["status"] = "done"
                    task["result"] = result
        self._log("external_result", True)

    # ------------------------------------------------------------------
    # 任务查询
    # ------------------------------------------------------------------

    def task_status(self, task_id: str) -> dict[str, Any] | None:
        """查询任务状态（含进度 / 错误 / 结果）。"""
        with self._lock:
            task = self._tasks.get(task_id)
            return dict(task) if task is not None else None

    def task_count(self) -> int:
        """当前任务表记录数（活动任务 + 最近 256 条终态记录）。"""
        with self._lock:
            return len(self._tasks)

    @property
    def applied_config(self) -> dict[str, Any]:
        """Legacy name for the most recently submitted configuration snapshot."""
        with self._lock:
            return deepcopy(self._submitted_config)

    @property
    def submitted_config(self) -> dict[str, Any]:
        """Return an isolated copy of the most recently submitted config snapshot."""
        with self._lock:
            return deepcopy(self._submitted_config)

    # ------------------------------------------------------------------
    # 日志（横切关注点）
    # ------------------------------------------------------------------

    def _log(self, event: str, ok: bool) -> None:
        if self._log_service is not None:
            self._log_service({"event": event, "requester": self._requester, "ok": ok})

    def __repr__(self) -> str:
        with self._lock:
            return (
                f"ServiceManager(requester={self._requester!r}, "
                f"tasks={len(self._tasks)}, scheduled={self.scheduled})"
            )

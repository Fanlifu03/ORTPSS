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
from collections.abc import Callable
from typing import Any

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


class ServiceManager:
    """服务管理器：服务层对外唯一总入口。"""

    def __init__(
        self,
        memory_manager: Any | None = None,
        log_service: Callable[[dict], None] | None = None,
        max_workers: int | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._memory_manager = memory_manager     # 核心区 MemoryManager
        self._requester = "service_manager"       # 服务层请求者标识
        self._log_service = log_service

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
        self._applied_config: dict[str, Any] = {}   # 已生效配置（配置下发）
        # 进度 / 错误回传（-> 业务层）
        self._progress_callbacks: list[Callable[[str, float], None]] = []
        self._error_callbacks: list[Callable[[str, BaseException], None]] = []

        # 外部动态内存管理器 -> 服务管理器（返回任务管理情况）
        if memory_manager is not None and memory_manager.external is not None:
            memory_manager.external.set_result_callback(self._on_external_result)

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

        支持的任务类型（kind）：
        - "compute"           : 一次性计算（params: fn, args, kwargs）
        - "stl_import"        : 导入 STL（params: path, block_name）
        - "simulation_start"  : 启动周期仿真（params: interval, step_fn）
        - "simulation_stop"   : 停止周期仿真
        - "simulation_step"   : 手动步进一步
        - "comm_send"         : 发送外部数据（params: data）
        - "allocate"          : 分配动态内存块（params: block_name）
        - "read"              : 读取动态内存（params: block_name, path, default, callback）
        - "write"             : 写入动态内存（params: block_name, path, value）
        - "display"           : 显示取数（params: block_name, path, default）
        - "resource_monitor"  : 资源监控快照（无参数；快照沿成果通路回传 GUI 面板）
        - "model_transform"   : 模型位姿变换（params: block_name, matrix——16 元素 4x4 行主序）
        - "config_apply"      : 配置下发生效（params: config）

        注：块释放不经信号链（资源管理器为自包含监控功能，不与上层交流；
        释放由核心层动态内存管理器 deallocate 提供）。
        """
        if not self.scheduled:
            return False
        handler = self._handlers().get(kind)
        if handler is None:
            self._report_error(task_id, ValueError(f"unknown signal kind: {kind!r}"))
            return False
        with self._lock:
            self._tasks[task_id] = {"kind": kind, "params": params, "status": "running"}
        try:
            handler(task_id, **params)
        except Exception as e:  # noqa: BLE001
            self._report_error(task_id, e)
            return False
        return True

    def cancel_signal(self, task_id: str) -> bool:
        """取消信号：标记协作式取消，中断对应任务。"""
        with self._lock:
            if task_id not in self._tasks:
                return False
            self._cancel_flags.add(task_id)
            self._tasks[task_id]["status"] = "cancelling"
        self._log("cancel", True)
        return True

    def is_cancelled(self, task_id: str) -> bool:
        """判断任务是否已收到取消信号。"""
        with self._lock:
            return task_id in self._cancel_flags

    # ------------------------------------------------------------------
    # 信号分发（服务管理器 -> 内存访问模块 / 执行模块）
    # ------------------------------------------------------------------

    def _handlers(self) -> dict[str, Callable[..., None]]:
        return {
            "compute": self._handle_compute,
            "stl_import": self._handle_stl_import,
            "simulation_start": self._handle_simulation_start,
            "simulation_stop": self._handle_simulation_stop,
            "simulation_step": self._handle_simulation_step,
            "comm_send": self._handle_comm_send,
            "allocate": self._handle_allocate,
            "read": self._handle_read,
            "write": self._handle_write,
            "display": self._handle_display,
            "resource_monitor": self._handle_resource_monitor,
            "model_transform": self._handle_model_transform,
            "config_apply": self._handle_config_apply,
        }

    def _handle_compute(
        self,
        task_id: str,
        fn: Callable[..., Any],
        args: tuple = (),
        kwargs: dict | None = None,
    ) -> None:
        """调度一次性计算（执行模块）。"""
        self._computation.run_oneshot(
            self._requester,
            task_id,
            fn,
            *args,
            on_progress=self._report_progress,
            on_error=self._report_error,
            **(kwargs or {}),
        )

    def _handle_stl_import(
        self, task_id: str, path: str, block_name: str | None = None
    ) -> None:
        """导入 STL：分配（任务化）+ 调度解析作业（执行模块）。

        块分配由服务管理器经外部动态内存管理器任务化下发
        （receive_task：登记任务 + 同步建块，分配完成有状态可查）；
        每个导入文件使用独立块（按文件名推导），支持多模型共存；
        解析 / 写入 / 显示回传由 STL 导入模块在计算模块
        （线程处理器）上异步执行，处理结果直接落地动态内存（经许可）。
        """
        block = block_name or block_name_for(path)
        ext = self._memory_manager.external if self._memory_manager is not None else None
        if ext is None or not ext.receive_task(task_id, block):
            self._report_error(
                task_id, RuntimeError(f"allocate failed: {block}")
            )
            return
        self._stl_import.run(
            self._requester,
            task_id,
            path,
            block_name=block,
            on_progress=self._report_progress,
            on_error=self._report_error,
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
        with self._lock:
            task = self._tasks.get(task_id)
            if task is not None:
                task["status"] = "done"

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
            with self._lock:
                task = self._tasks.get(task_id)
                if task is not None:
                    if status == "allocated":
                        task["status"] = "done"
                        task["result"] = {"block": block_name}
                    else:
                        task["status"] = "error"
                        task["error"] = RuntimeError(f"allocate failed: {block_name}")
        else:
            self._report_error(
                task_id,
                RuntimeError("external dynamic memory manager not set"),
            )

    def _handle_read(
        self,
        task_id: str,
        block_name: str,
        path: str,
        default: Any = None,
        callback: Callable[[Any], None] | None = None,
    ) -> None:
        """读取动态内存（内存访问模块 / 内存读取模块）。"""
        self._read.read_async(
            self._requester, block_name, path, callback=callback, default=default
        )

    def _handle_write(
        self, task_id: str, block_name: str, path: str, value: Any
    ) -> None:
        """写入动态内存（内存访问模块 / 内存写入模块）。"""
        self._write.write(self._requester, block_name, path, value)

    def _handle_display(
        self,
        task_id: str,
        block_name: str,
        path: str,
        default: Any = None,
    ) -> None:
        """显示取数（内存访问模块 / 显示模块，非阻塞——结果沿成果通路回传）。"""
        self._display.display_async(self._requester, block_name, path, default=default)

    def _handle_resource_monitor(self, task_id: str) -> None:
        """资源监控快照（资源管理器）：快照沿成果通路回传 GUI 面板。

        业务层 resource_monitor 信号 -> 本处理器：资源管理器生成快照
        （块元数据核心层直读 + 标签值经监控器读取），经显示模块
        dispatch_result 沿成果通路（成果调度器 -> 输出交互器）推送。
        """
        rows = self._resource.snapshot()
        with self._lock:
            task = self._tasks.get(task_id)
            if task is not None:
                task["status"] = "done"
                task["result"] = {"blocks": len(rows)}
        self._display.dispatch_result(rows)

    def _handle_model_transform(
        self,
        task_id: str,
        block_name: str = "stl_models",
        matrix: list[float] | None = None,
    ) -> None:
        """模型位姿变换（执行模块 / 模型位姿模块）：单任务读-变-写 + 重算 PCA + 重渲染。"""
        if matrix is None or len(matrix) != 16:
            self._report_error(
                task_id, ValueError("model_transform requires a 16-element matrix")
            )
            return
        self._model_transform.run(
            self._requester,
            task_id,
            block_name,
            [float(v) for v in matrix],
            on_progress=self._report_progress,
            on_error=self._report_error,
        )

    def _handle_config_apply(self, task_id: str, config: dict) -> None:
        """配置下发生效（业务层 -> 服务层）。

        记录已生效配置并登记任务完成；执行模块可经 applied_config 查询。
        """
        with self._lock:
            self._applied_config = dict(config)
            task = self._tasks.get(task_id)
            if task is not None:
                task["status"] = "done"
                task["result"] = {"config": self._applied_config}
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
                if task is not None:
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
        """当前登记任务数量。"""
        with self._lock:
            return len(self._tasks)

    @property
    def applied_config(self) -> dict[str, Any]:
        """最近一次下发生效的配置。"""
        with self._lock:
            return dict(self._applied_config)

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

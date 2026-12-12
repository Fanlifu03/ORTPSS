"""业务调度器 (BusinessScheduler)。

业务层核心调度单元，组合三个子组件与功能业务模块：
- 获取输入信号（SignalAcquisition）：接收交互层低频信号
- 模块交互（ModuleInteraction）：信号分发中心
- 服务调度器（ServiceScheduler）：向服务层发送信号 / 取消信号，接收进度 / 错误
- 成果调度器（ResultScheduler）：接收显示模块数据，输出到交互层
- 功能设置（FunctionConfig）与功能设置UI（FunctionConfigUI）

装配关系（业务层内部 + 与服务层对接）：
- 获取输入信号 -> 模块交互（信号分发）
- 功能设置 -> 模块交互（传递信号 / 取消信号）
- 模块交互 -> 功能设置UI（激活 / 进度 / 失败错误）
- 模块交互 -> 服务调度器（信号 / 取消信号 / 配置下发）
- 服务调度器 -> 模块交互（进度 / 失败错误回传）
- 服务调度器 -> 服务管理器（信号 / 取消信号 / 配置下发）
- 服务管理器 -> 服务调度器（进度 / 错误）
- 显示模块 -> 成果调度器（返回数据）
- 成果调度器 -> 输出交互器（输出内容）
"""

from __future__ import annotations

import threading
from typing import Any, Callable

from .modules.function_config import FunctionConfig
from .modules.function_config_ui import FunctionConfigUI
from .scheduler.module_interaction import ModuleInteraction
from .scheduler.result_scheduler import ResultScheduler
from .scheduler.service_scheduler import ServiceScheduler
from .scheduler.signal_acquisition import SignalAcquisition


class BusinessScheduler:
    """业务调度器：业务层对外总入口。"""

    def __init__(
        self,
        service_manager: Any | None = None,
        log_service: Callable[[dict], None] | None = None,
        default_config: dict | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._log_service = log_service

        # 子组件
        self._acquisition = SignalAcquisition(log_service=log_service)
        self._interaction = ModuleInteraction(log_service=log_service)
        self._service_scheduler = ServiceScheduler(
            service_manager=service_manager, log_service=log_service
        )
        self._result = ResultScheduler(log_service=log_service)
        # 功能业务模块
        self._config = FunctionConfig(
            default_config=default_config, log_service=log_service
        )
        self._config_ui = FunctionConfigUI(log_service=log_service)

        # ---- 业务层内部装配 ----
        self._acquisition.set_module_interaction(self._interaction)
        self._interaction.set_service_scheduler(self._service_scheduler)
        self._interaction.set_config_ui(self._config_ui)
        self._config.set_module_interaction(self._interaction)
        self._config_ui.set_function_config(self._config)
        self._service_scheduler.set_progress_callback(self._interaction.report_progress)
        self._service_scheduler.set_error_callback(self._interaction.report_error)

        # ---- 与服务层对接 ----
        if service_manager is not None:
            # 服务管理器 -> 服务调度器（进度 / 错误回传）
            service_manager.set_progress_callback(self._service_scheduler.on_progress)
            service_manager.set_error_callback(self._service_scheduler.on_error)
            # 显示模块 -> 成果调度器（返回数据）
            service_manager.display.set_result_callback(self._result.on_result)

        self._log("business_ready", True)

    # ------------------------------------------------------------------
    # 子组件访问
    # ------------------------------------------------------------------

    @property
    def acquisition(self) -> SignalAcquisition:
        """获取输入信号。"""
        return self._acquisition

    @property
    def interaction(self) -> ModuleInteraction:
        """模块交互。"""
        return self._interaction

    @property
    def service_scheduler(self) -> ServiceScheduler:
        """服务调度器。"""
        return self._service_scheduler

    @property
    def result_scheduler(self) -> ResultScheduler:
        """成果调度器。"""
        return self._result

    @property
    def function_config(self) -> FunctionConfig:
        """功能设置。"""
        return self._config

    @property
    def function_config_ui(self) -> FunctionConfigUI:
        """功能设置UI。"""
        return self._config_ui

    # ------------------------------------------------------------------
    # 对外入口（交互层调用）
    # ------------------------------------------------------------------

    def receive_input(self, signal: dict) -> bool:
        """接收交互层低频信号（经获取输入信号）。"""
        return self._acquisition.receive(signal)

    def set_output_interactor(self, output_interactor: Any) -> None:
        """设置交互层输出交互器（成果出口）。"""
        self._result.set_output_interactor(output_interactor)

    def on_result(self, data: Any) -> None:
        """显示模块返回数据（服务层 -> 成果调度器）。"""
        self._result.on_result(data)

    # ------------------------------------------------------------------
    # 功能模块注册（模块交互）
    # ------------------------------------------------------------------

    def register_handler(self, kind: str, handler: Callable[[dict], Any]) -> None:
        """注册功能模块信号处理器。"""
        self._interaction.register_handler(kind, handler)

    def unregister_handler(self, kind: str) -> None:
        """注销功能模块信号处理器。"""
        self._interaction.unregister_handler(kind)

    # ------------------------------------------------------------------
    # 日志
    # ------------------------------------------------------------------

    def _log(self, event: str, ok: bool) -> None:
        if self._log_service is not None:
            self._log_service({"event": event, "layer": "business", "ok": ok})

    def __repr__(self) -> str:
        with self._lock:
            return (
                f"BusinessScheduler(acquisition={self._acquisition!r}, "
                f"result={self._result!r}, config={self._config!r})"
            )

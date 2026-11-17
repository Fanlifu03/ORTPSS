"""模块交互 (ModuleInteraction)。

业务调度器子组件：信号分发中心
- 接收获取输入信号分发的低频信号
- 接收功能设置下发的信号 / 取消信号
- 向功能设置UI回传激活 / 进度 / 失败错误
- 向服务调度器转发信号 / 取消信号 / 配置下发

对应架构关系：
- 获取输入信号 -> 模块交互 : 信号分发
- 功能设置 -> 模块交互 : 传递信号 / 取消信号
- 模块交互 -> 功能设置UI : 激活 / 进度 / 失败错误
- 模块交互 -> 服务调度器 : 信号 / 取消信号 / 配置下发
- 服务调度器 -> 模块交互 : 进度 / 失败错误
"""

from __future__ import annotations

from copy import deepcopy
import threading
from typing import Any, Callable


class ModuleInteraction:
    """模块交互：业务层信号分发中心。"""

    def __init__(
        self,
        service_scheduler: Any | None = None,
        config_ui: Any | None = None,
        log_service: Callable[[dict], None] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._service_scheduler = service_scheduler   # ServiceScheduler
        self._config_ui = config_ui                   # FunctionConfigUI
        self._log_service = log_service
        # 功能模块信号处理器：kind -> handler(signal)
        self._handlers: dict[str, Callable[[dict], Any]] = {}

    def set_service_scheduler(self, service_scheduler: Any) -> None:
        """设置服务调度器。"""
        with self._lock:
            self._service_scheduler = service_scheduler

    def set_config_ui(self, config_ui: Any) -> None:
        """设置功能设置UI。"""
        with self._lock:
            self._config_ui = config_ui

    # ------------------------------------------------------------------
    # 功能模块注册
    # ------------------------------------------------------------------

    def register_handler(self, kind: str, handler: Callable[[dict], Any]) -> None:
        """注册功能模块信号处理器：handler(signal) -> 处理结果。"""
        with self._lock:
            self._handlers[kind] = handler

    def unregister_handler(self, kind: str) -> None:
        """注销功能模块信号处理器。"""
        with self._lock:
            self._handlers.pop(kind, None)

    # ------------------------------------------------------------------
    # 信号分发（获取输入信号 -> 模块交互）
    # ------------------------------------------------------------------

    def dispatch(self, signal: dict) -> bool:
        """分发低频信号。

        优先交给功能模块处理器；未注册的信号转发到服务调度器。
        signal 约定：{"task_id": ..., "kind": ..., 其它参数...}
        """
        task_id = signal.get("task_id")
        kind = signal.get("kind")
        if task_id is None or kind is None:
            return False
        with self._lock:
            handler = self._handlers.get(kind)
        if handler is not None:
            return bool(handler(signal))
        # UI gateway commands must always receive a deterministic business reply.
        # Keep the historic low-level service signal path for internal callers.
        request = signal.get("request")
        if isinstance(request, dict):
            from business.modules.ui_shell import reply_to
            try:
                reply = reply_to(
                    signal, status="rejected", source="sample" if request.get("mode") == "preview" else "live",
                    reason_code="unknown_ui_command", message="未知的工作台命令。",
                )
            except (TypeError, ValueError):
                return False
            self.on_result(reply)
            return False
        # 未由模块处理 -> 转发到服务调度器
        params = {k: v for k, v in signal.items() if k not in ("task_id", "kind")}
        return self.forward(task_id, kind, **params)

    # ------------------------------------------------------------------
    # 转发到服务调度器（模块交互 -> 服务调度器）
    # ------------------------------------------------------------------

    def forward(self, task_id: str, kind: str, **params: Any) -> bool:
        """转发信号 / 取消信号到服务调度器。"""
        with self._lock:
            ss = self._service_scheduler
        if ss is None:
            return False
        if kind == "cancel":
            return ss.send_cancel(task_id)
        return ss.send_signal(task_id, kind, **params)

    def push_config(self, config: dict) -> bool:
        """将配置快照下发到服务调度器。"""
        with self._lock:
            ss = self._service_scheduler
        if ss is None:
            return False
        return ss.push_config(config)

    # ------------------------------------------------------------------
    # 进度 / 错误回传（服务调度器 -> 模块交互 -> 功能设置UI）
    # ------------------------------------------------------------------

    def report_progress(self, task_id: str, progress: float) -> None:
        """回传进度到功能设置UI。"""
        with self._lock:
            ui = self._config_ui
        if ui is not None:
            ui.show_progress(task_id, progress)
        if self._log_service is not None:
            self._log_service(
                {"event": "progress", "task_id": task_id, "progress": progress, "ok": True}
            )

    def report_error(self, task_id: str, error: BaseException) -> None:
        """回传失败错误到功能设置UI。"""
        with self._lock:
            ui = self._config_ui
        if ui is not None:
            ui.show_error(task_id, error)
        if self._log_service is not None:
            self._log_service(
                {"event": "error", "task_id": task_id, "ok": False}
            )

    def __repr__(self) -> str:
        with self._lock:
            return (
                f"ModuleInteraction(handlers={sorted(self._handlers)}, "
                f"ss={'set' if self._service_scheduler else 'none'})"
            )

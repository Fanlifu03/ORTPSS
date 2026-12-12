"""服务调度器 (ServiceScheduler)。

业务调度器子组件：
- 向服务层（服务管理器）发送信号 / 取消信号
- 提交配置快照
- 接收服务管理器回传的进度 / 错误

对应架构关系：
- 模块交互 -> 服务调度器 : 信号 / 取消信号 / 配置下发
- 服务调度器 -> 服务管理器 : 信号 / 取消信号
- 服务管理器 -> 服务调度器 : 进度 / 错误
"""

from __future__ import annotations

from copy import deepcopy
import threading
from typing import Any, Callable


class ServiceScheduler:
    """服务调度器：业务层与服务层的桥接。"""

    def __init__(
        self,
        service_manager: Any | None = None,
        log_service: Callable[[dict], None] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._svc = service_manager                # ServiceManager
        self._log_service = log_service
        # 进度 / 错误回传回调（-> 模块交互）
        self._progress_callbacks: list[Callable[[str, float], None]] = []
        self._error_callbacks: list[Callable[[str, BaseException], None]] = []

    def set_service_manager(self, service_manager: Any) -> None:
        """设置服务层服务管理器。"""
        with self._lock:
            self._svc = service_manager

    # ------------------------------------------------------------------
    # 发送信号 / 取消信号（业务层 -> 服务层）
    # ------------------------------------------------------------------

    def send_signal(self, task_id: str, kind: str, **params: Any) -> bool:
        """向服务管理器发送信号。"""
        with self._lock:
            svc = self._svc
        if svc is None:
            return False
        ok = svc.receive_signal(task_id, kind, **params)
        self._log("service_send", task_id, ok)
        return ok

    def send_cancel(self, task_id: str) -> bool:
        """向服务管理器发送取消信号。"""
        with self._lock:
            svc = self._svc
        if svc is None:
            return False
        ok = svc.cancel_signal(task_id)
        self._log("service_cancel", task_id, ok)
        return ok

    def push_config(self, config: dict) -> bool:
        """提交配置快照（业务层 -> 服务层）。"""
        with self._lock:
            svc = self._svc
        if svc is None:
            return False
        task_id = f"cfg_{id(config)}"
        ok = svc.receive_signal(task_id, "config_apply", config=config)
        self._log("config_push", task_id, ok)
        return ok

    # ------------------------------------------------------------------
    # 接收进度 / 错误（服务管理器回传 -> 模块交互）
    # ------------------------------------------------------------------

    def on_progress(self, task_id: str, progress: float) -> None:
        """服务管理器回传进度。"""
        with self._lock:
            callbacks = list(self._progress_callbacks)
        for cb in callbacks:
            cb(task_id, progress)

    def on_error(self, task_id: str, error: BaseException) -> None:
        """服务管理器回传错误。"""
        with self._lock:
            callbacks = list(self._error_callbacks)
        for cb in callbacks:
            cb(task_id, error)

    def set_progress_callback(self, callback: Callable[[str, float], None]) -> None:
        """设置进度回传回调（模块交互订阅）。"""
        with self._lock:
            self._progress_callbacks.append(callback)

    def set_error_callback(
        self, callback: Callable[[str, BaseException], None]
    ) -> None:
        """设置错误回传回调（模块交互订阅）。"""
        with self._lock:
            self._error_callbacks.append(callback)

    # ------------------------------------------------------------------
    # 日志
    # ------------------------------------------------------------------

    def _log(self, event: str, task_id: str, ok: bool) -> None:
        if self._log_service is not None:
            self._log_service({"event": event, "task_id": task_id, "ok": ok})

    def __repr__(self) -> str:
        with self._lock:
            return f"ServiceScheduler(svc={'set' if self._svc else 'none'})"

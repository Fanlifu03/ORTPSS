"""内存管理器 (MemoryManager)。

核心区对外总入口：
- 接收服务管理器的调度信号（1. 调度信号）
- 返回「允许发送」授权（2. 允许发送）
- 持有并协调静态内存 / 动态内存 / 外部动态内存管理器
- 发送日志事件（横切关注点）
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any


class MemoryManager:
    """内存管理器：核心区对外总入口与调度授权者。"""

    def __init__(
        self,
        static_memory_manager: Any | None = None,
        dynamic_memory_manager: Any | None = None,
        external_dynamic_memory_manager: Any | None = None,
        log_service: Callable[[dict], None] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._static_mgr = static_memory_manager      # StaticMemoryManager
        self._dyn_mgr = dynamic_memory_manager        # DynamicMemoryManager
        self._ext_mgr = external_dynamic_memory_manager  # ExternalDynamicMemoryManager
        self._log_service = log_service               # 日志服务
        self._scheduled: set[str] = set()             # 已调度请求者

    # ------------------------------------------------------------------
    # 协作注入
    # ------------------------------------------------------------------

    def set_static_memory_manager(self, smgr: Any) -> None:
        """设置静态内存管理器。"""
        with self._lock:
            self._static_mgr = smgr

    def set_dynamic_memory_manager(self, dmgr: Any) -> None:
        """设置动态内存管理器。"""
        with self._lock:
            self._dyn_mgr = dmgr

    def set_external_dynamic_memory_manager(self, emgr: Any) -> None:
        """设置外部动态内存管理器。"""
        with self._lock:
            self._ext_mgr = emgr

    def set_log_service(self, log_service: Callable[[dict], None]) -> None:
        """设置日志服务。"""
        with self._lock:
            self._log_service = log_service

    # ------------------------------------------------------------------
    # 调度信号（服务管理器 -> 内存管理器：1. 调度信号）
    # ------------------------------------------------------------------

    def receive_schedule(self, requester: str) -> bool:
        """接收服务管理器的调度信号。"""
        with self._lock:
            self._scheduled.add(requester)
            self._log_event("schedule", requester, True)
            return True

    # ------------------------------------------------------------------
    # 允许发送（内存管理器 -> 服务管理器：2. 允许发送）
    # ------------------------------------------------------------------

    def allow_send(self, requester: str) -> bool:
        """允许发送：仅已调度请求者可获授权。"""
        with self._lock:
            allowed = requester in self._scheduled
            self._log_event("allow_send", requester, allowed)
            return allowed

    def revoke_schedule(self, requester: str) -> None:
        """撤销调度授权。"""
        with self._lock:
            self._scheduled.discard(requester)

    # ------------------------------------------------------------------
    # 日志事件（横切关注点）
    # ------------------------------------------------------------------

    def _log_event(self, event: str, requester: str, ok: bool) -> None:
        if self._log_service is not None:
            self._log_service(
                {"event": event, "requester": requester, "ok": ok}
            )

    # ------------------------------------------------------------------
    # 访问管理的子组件
    # ------------------------------------------------------------------

    @property
    def static_memory(self) -> Any | None:
        """静态内存管理器。"""
        with self._lock:
            return self._static_mgr

    @property
    def dynamic_memory(self) -> Any | None:
        """动态内存管理器。"""
        with self._lock:
            return self._dyn_mgr

    @property
    def external(self) -> Any | None:
        """外部动态内存管理器。"""
        with self._lock:
            return self._ext_mgr

    def __repr__(self) -> str:
        with self._lock:
            return f"MemoryManager(scheduled={len(self._scheduled)})"

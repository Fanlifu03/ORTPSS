"""监控器 (Monitor)。

资源管理器的子组件，负责动态内存块的**监控读取**：
- 经内存读取模块读取指定路径数据并回调
- 日志事件（横切关注点）

对应架构关系：
- 资源管理器 -> 监控器 : 组合（监控职责）
- 监控器 -> 内存读取模块 : 调用读取（监控）
"""

from __future__ import annotations

import threading
from typing import Any, Callable


class Monitor:
    """监控器：经内存读取模块读取动态内存块数据（监控）。"""

    def __init__(
        self,
        memory_read_module: Any | None = None,
        log_service: Callable[[dict], None] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._read = memory_read_module      # MemoryReadModule
        self._log_service = log_service

    def set_read_module(self, module: Any) -> None:
        """设置内存读取模块。"""
        with self._lock:
            self._read = module

    def monitor(
        self,
        requester: str,
        block_name: str,
        path: str,
        callback: Callable[[Any], None] | None = None,
        default: Any = None,
        timeout: float | None = None,
        log_event: bool = True,
    ) -> Any:
        """监控读取：经内存读取模块读取指定路径数据并回调。

        log_event=False 时静默（不记 resource_monitor 日志），
        用于 UI 周期轮询等高频读取，避免日志刷屏。
        """
        with self._lock:
            read = self._read
        if read is None:
            return default
        value = read.read(requester, block_name, path, default, timeout=timeout)
        if callback is not None:
            callback(value)
        if log_event:
            self._log("resource_monitor", requester, True)
        return value

    # ------------------------------------------------------------------
    # 日志（横切关注点）
    # ------------------------------------------------------------------

    def _log(self, event: str, requester: str, ok: bool) -> None:
        if self._log_service is not None:
            self._log_service(
                {"event": event, "requester": requester, "ok": ok}
            )

    def __repr__(self) -> str:
        with self._lock:
            return f"Monitor(read={'set' if self._read else 'none'})"

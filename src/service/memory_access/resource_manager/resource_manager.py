"""资源管理器 (ResourceManager)。

门面：组合释放器 / 监控器两个子组件，管理动态内存资源的释放与监控：
- 释放：委托释放器（经内存写入模块）
- 监控：委托监控器（经内存读取模块）

块分配不属于资源管理器职责：由服务管理器经外部动态内存管理器
任务化下发（receive_task，核心区唯一分配入口）。
子组件按职责分文件组合在 resource_manager/ 文件夹。

对应架构关系：
- 资源管理器 -> 释放器 : 组合（释放）
- 资源管理器 -> 监控器 : 组合（监控）
- 释放器 -> 内存写入模块 : 调用写入（释放）
- 监控器 -> 内存读取模块 : 调用读取（监控）
"""

from __future__ import annotations

import threading
from typing import Any, Callable

from .monitor import Monitor
from .releaser import Releaser


class ResourceManager:
    """资源管理器（门面）：组合释放器 / 监控器，统一对外。"""

    def __init__(
        self,
        memory_read_module: Any | None = None,
        memory_write_module: Any | None = None,
        log_service: Callable[[dict], None] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._releaser = Releaser(
            memory_write_module=memory_write_module, log_service=log_service
        )
        self._monitor = Monitor(
            memory_read_module=memory_read_module, log_service=log_service
        )

    # ------------------------------------------------------------------
    # 子组件访问
    # ------------------------------------------------------------------

    @property
    def releaser(self) -> Releaser:
        """释放器（经写入模块释放动态内存块）。"""
        return self._releaser

    @property
    def monitor_component(self) -> Monitor:
        """监控器（经读取模块监控读取）。

        命名为 monitor_component 以避开同名方法 monitor()。
        """
        return self._monitor

    # ------------------------------------------------------------------
    # 模块注入（转发子组件）
    # ------------------------------------------------------------------

    def set_read_module(self, module: Any) -> None:
        """设置内存读取模块（转交监控器）。"""
        self._monitor.set_read_module(module)

    def set_write_module(self, module: Any) -> None:
        """设置内存写入模块（转交释放器）。"""
        self._releaser.set_write_module(module)

    # ------------------------------------------------------------------
    # 释放（委托释放器，经写入模块）
    # ------------------------------------------------------------------

    def release(
        self,
        requester: str,
        block_name: str,
        timeout: float | None = None,
    ) -> bool:
        """释放动态内存块（委托释放器，经写入模块）。"""
        return self._releaser.release(requester, block_name, timeout=timeout)

    # ------------------------------------------------------------------
    # 监控（委托监控器，经读取模块）
    # ------------------------------------------------------------------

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
        """监控读取（委托监控器，经读取模块）。

        log_event=False 时静默（不记日志），用于 UI 周期轮询等高频读取。
        """
        return self._monitor.monitor(
            requester,
            block_name,
            path,
            callback=callback,
            default=default,
            timeout=timeout,
            log_event=log_event,
        )

    def __repr__(self) -> str:
        with self._lock:
            return (
                f"ResourceManager(releaser={self._releaser!r}, "
                f"monitor={self._monitor!r})"
            )

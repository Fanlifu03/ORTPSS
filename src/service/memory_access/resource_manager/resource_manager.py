"""资源管理器 (ResourceManager)。

门面：组合分配器 / 释放器 / 监控器三个子组件，统一管理动态内存资源：
- 分配：委托分配器（经内存写入模块）
- 释放：委托释放器（经内存写入模块）
- 监控：委托监控器（经内存读取模块）

拆分前单文件职责较多，现按职责分为不同文件，组合在 resource_manager/ 文件夹；
对外接口（构造参数 / allocate / release / monitor / set_read_module /
set_write_module）保持不变，服务管理器与执行模块无需改动。

对应架构关系：
- 资源管理器 -> 分配器 : 组合（分配）
- 资源管理器 -> 释放器 : 组合（释放）
- 资源管理器 -> 监控器 : 组合（监控）
- 分配器 / 释放器 -> 内存写入模块 : 调用写入（分配 / 释放）
- 监控器 -> 内存读取模块 : 调用读取（监控）
"""

from __future__ import annotations

import threading
from typing import Any, Callable

from .allocator import Allocator
from .monitor import Monitor
from .releaser import Releaser


class ResourceManager:
    """资源管理器（门面）：组合分配器 / 释放器 / 监控器，统一对外。"""

    def __init__(
        self,
        memory_read_module: Any | None = None,
        memory_write_module: Any | None = None,
        log_service: Callable[[dict], None] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._allocator = Allocator(
            memory_write_module=memory_write_module, log_service=log_service
        )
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
    def allocator(self) -> Allocator:
        """分配器（经写入模块分配动态内存块）。"""
        return self._allocator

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
        """设置内存写入模块（转交分配器 / 释放器）。"""
        self._allocator.set_write_module(module)
        self._releaser.set_write_module(module)

    # ------------------------------------------------------------------
    # 分配 / 释放（委托子组件，经写入模块）
    # ------------------------------------------------------------------

    def allocate(
        self,
        requester: str,
        block_name: str,
        timeout: float | None = None,
    ) -> Any | None:
        """分配动态内存块（委托分配器，经写入模块）。"""
        return self._allocator.allocate(requester, block_name, timeout=timeout)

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
    ) -> Any:
        """监控读取（委托监控器，经读取模块）。"""
        return self._monitor.monitor(
            requester,
            block_name,
            path,
            callback=callback,
            default=default,
            timeout=timeout,
        )

    def __repr__(self) -> str:
        with self._lock:
            return (
                f"ResourceManager(allocator={self._allocator!r}, "
                f"releaser={self._releaser!r}, monitor={self._monitor!r})"
            )

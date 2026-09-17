"""资源管理器 (ResourceManager)。

服务层内存访问模块的子组件：动态内存监控（门面 + 监控器）：
- 门面：monitor（监控读取）/ snapshot（快照枚举）
- 监控：经内存读取模块读取块内标签值（支持静默模式）
- 快照：枚举块元数据（核心层直读）+ 标签值读取，供 GUI 资源监控面板展示

UI 不在本包：资源监控面板位于交互层 `interaction/gui/`，面板周期经
交互层 -> 业务层（resource_monitor 信号）请求快照，快照沿成果通路
（显示模块 -> 成果调度器 -> 输出交互器 -> Qt 信号）回传面板渲染。

块分配 / 释放均不属于资源管理器职责：
- 分配由服务管理器经外部动态内存管理器任务化下发（见功能一）；
- 释放由核心层动态内存管理器提供（deallocate），不经本模块。

对应架构关系：
- 资源管理器 -> 监控器 : 组合（监控）
- 监控器 -> 内存读取模块 : 调用读取（监控）
- 资源管理器 -> 核心层动态内存管理器 : 块元数据直读（快照枚举）
"""

from __future__ import annotations

import threading
from typing import Any, Callable

from .monitor import Monitor


def _iter_block_paths(block: Any, max_depth: int = 4) -> list[str]:
    """深度优先列出动态内存块中有值的标签路径（限深，防大块拖慢轮询）。"""
    unset = object()  # 哨兵：区分「未设置值」与「值为 None」
    paths: list[str] = []
    stack: list[tuple[str, int]] = [("", 0)]
    while stack:
        prefix, depth = stack.pop()
        for key in block.keys(prefix):
            path = f"{prefix}.{key}" if prefix else key
            if block.get(path, unset) is not unset:
                paths.append(path)
            if depth < max_depth:
                stack.append((path, depth + 1))
    return paths


class ResourceManager:
    """资源管理器（门面）：组合监控器，提供监控读取与快照。"""

    def __init__(
        self,
        memory_read_module: Any | None = None,
        dynamic_memory_manager: Any | None = None,
        requester: str = "service_manager",
        log_service: Callable[[dict], None] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._monitor = Monitor(
            memory_read_module=memory_read_module, log_service=log_service
        )
        self._dyn_mgr = dynamic_memory_manager   # DynamicMemoryManager（元数据直读）
        self._requester = requester
        self._log_service = log_service

    # ------------------------------------------------------------------
    # 子组件访问
    # ------------------------------------------------------------------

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

    # ------------------------------------------------------------------
    # 快照（块元数据直读 + 标签值监控读取，供 UI 周期轮询）
    # ------------------------------------------------------------------

    def snapshot(self) -> list[dict]:
        """生成动态内存快照：每块一行（block / version / closed / items）。

        块元数据（名称 / 版本 / 状态 / 标签树）直读核心层动态内存管理器
        （RLock 保护）；标签值经监控器 -> 内存读取模块 -> 线程处理器读取
        （静默模式，timeout=1.0）。块在枚举间被释放 / 读取失败均优雅跳过。
        """
        rows: list[dict] = []
        with self._lock:
            dyn_mgr = self._dyn_mgr
        if dyn_mgr is None:
            return rows
        for name in dyn_mgr.block_names():
            block = dyn_mgr.get_block(name)
            if block is None:
                continue
            closed = block.closed
            version = block.version
            paths: list[str] = []
            if not closed:
                try:
                    paths = _iter_block_paths(block)
                except Exception:  # noqa: BLE001 — 块可能在枚举间被释放
                    paths = []
            items: list[tuple[str, Any]] = []
            for path in paths:
                try:
                    value = self._monitor.monitor(
                        self._requester,
                        name,
                        path,
                        default=None,
                        timeout=1.0,
                        log_event=False,
                    )
                except Exception as exc:  # noqa: BLE001 — 线程池停止 / 许可缺失
                    value = f"<读取失败: {exc}>"
                items.append((path, value))
            rows.append(
                {"block": name, "version": version, "closed": closed, "items": items}
            )
        return rows

    def __repr__(self) -> str:
        with self._lock:
            return (
                f"ResourceManager(monitor={self._monitor!r}, "
                f"dyn_mgr={'set' if self._dyn_mgr is not None else 'none'})"
            )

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
import warnings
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
        """Deprecated compatibility snapshot; diagnostics() is the supported schema."""
        warnings.warn("ResourceManager.snapshot() is deprecated; use diagnostics()", DeprecationWarning, stacklevel=2)
        rows: list[dict] = []
        with self._lock:
            dyn_mgr = self._dyn_mgr
        if dyn_mgr is None:
            return rows
        for name in dyn_mgr.block_names():
            block = dyn_mgr.get_block(name)
            if block is None:
                continue
            paths: list[str] = []
            try:
                paths = _iter_block_paths(block)
                snapshot = block.snapshot_metadata(paths)
            except RuntimeError:
                continue
            items = [(path, snapshot["values"].get(path)) for path in paths]
            rows.append(
                {"block": name, "version": snapshot["version"], "closed": snapshot["closed"], "items": items}
            )
        return rows

    def diagnostics(self) -> list[dict]:
        """Return a small snapshot without copying meshes or waiting on worker reads."""
        with self._lock:
            manager = self._dyn_mgr
        if manager is None or not manager.has_permit(self._requester):
            return []
        rows = []
        for name in manager.block_names():
            block = manager.get_block(name)
            if block is None:
                continue
            try:
                snapshot = block.snapshot_metadata(("source", "pca", "mesh"))
                closed = snapshot["closed"]
                tags = snapshot["tags"]
                values = snapshot["values"]
                source = None if closed else values.get("source")
                has_model = "mesh" in tags
                rows.append({
                    "block": name, "version": snapshot["version"], "closed": closed,
                    "source": source if isinstance(source, str) else name,
                    "pca": values.get("pca") if has_model else None,
                    "has_model": has_model, "tags": tags,
                })
            except RuntimeError:  # released between enumeration and read
                continue
        return rows

    def __repr__(self) -> str:
        with self._lock:
            return (
                f"ResourceManager(monitor={self._monitor!r}, "
                f"dyn_mgr={'set' if self._dyn_mgr is not None else 'none'})"
            )

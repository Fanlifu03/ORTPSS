"""显示模块 (DisplayModule)。

从内存读取模块获取数据，向成果调度器返回数据：
- 经读取模块取数
- 将数据通过回调返回给成果调度器（业务层）

对应架构关系：
- 显示模块 -> 内存读取模块 : 获取数据
- 显示模块 -> 成果调度器 : 返回数据
"""

from __future__ import annotations

import threading
from typing import Any, Callable


class DisplayModule:
    """显示模块：从读取模块取数，向成果调度器回传数据。"""

    def __init__(
        self,
        memory_read_module: Any | None = None,
        log_service: Callable[[dict], None] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._read = memory_read_module        # MemoryReadModule
        self._result_callback: Callable[[Any], None] | None = None  # 成果调度器
        self._log_service = log_service

    def set_read_module(self, module: Any) -> None:
        """设置内存读取模块。"""
        with self._lock:
            self._read = module

    def set_result_callback(self, callback: Callable[[Any], None]) -> None:
        """设置成果调度器回调（业务层）。"""
        with self._lock:
            self._result_callback = callback

    # ------------------------------------------------------------------
    # 取数并回传
    # ------------------------------------------------------------------

    def display(
        self,
        requester: str,
        block_name: str,
        path: str,
        default: Any = None,
        timeout: float | None = None,
    ) -> Any:
        """同步取数：从读取模块取数并回传成果调度器。"""
        with self._lock:
            read = self._read
        if read is None:
            return default
        value = read.read(requester, block_name, path, default, timeout=timeout)
        self._dispatch(value)
        return value

    def display_async(
        self,
        requester: str,
        block_name: str,
        path: str,
        callback: Callable[[Any], None] | None = None,
        default: Any = None,
    ) -> Any:
        """异步取数：经读取模块异步取数后回传成果调度器。

        读取任务提交到线程处理器后立即返回（不阻塞调用方），
        回调在读取 worker 上执行——执行模块的作业可安全调用
        （不会造成线程池内工人等待工人）。
        """
        with self._lock:
            read = self._read
        if read is None:
            return default

        def _on_data(value: Any) -> None:
            if callback is not None:
                callback(value)
            self._dispatch(value)

        return read.read_async(requester, block_name, path, callback=_on_data, default=default)

    def dispatch_result(self, value: Any) -> None:
        """推送服务层计算类成果沿成果通路回传（非内存读取场景）。

        如资源监控快照：ServiceManager 生成快照后经本方法回传，
        _dispatch -> 成果调度器 -> 输出交互器 -> 显示。
        """
        self._dispatch(value)

    # ------------------------------------------------------------------
    # 内部
    # ------------------------------------------------------------------

    def _dispatch(self, value: Any) -> None:
        """回传成果调度器。"""
        with self._lock:
            callback = self._result_callback
        if callback is not None:
            callback(value)
        if self._log_service is not None:
            self._log_service({"event": "display", "ok": True})

    def __repr__(self) -> str:
        with self._lock:
            return (
                f"DisplayModule(read={'set' if self._read else 'none'}, "
                f"result_cb={'set' if self._result_callback else 'none'})"
            )

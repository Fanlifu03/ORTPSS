"""高频节流器 (ThrottleCoalescer)。

高频事件节流合并为低频信号：
- 相同类型（kind）的高频事件合并为「最新状态」
- 按节流周期定时下发低频信号到业务层（获取输入信号）
- 支持手动立即下发（flush）

对应架构关系：
- 输入交互器 -> 高频节流器 : 高频事件（待节流）
- 高频节流器 -> 获取输入信号 : 低频信号
"""

from __future__ import annotations

import threading
from typing import Any, Callable


class ThrottleCoalescer:
    """高频节流器：高频事件节流合并为低频信号。"""

    def __init__(
        self,
        interval: float = 0.05,
        sink: Callable[[dict], Any] | None = None,
        log_service: Callable[[dict], None] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._interval = max(interval, 1e-3)
        self._sink = sink                     # 低频信号出口（业务层获取输入信号）
        self._log_service = log_service
        self._pending: dict[str, dict] = {}   # kind -> 最新信号
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------------
    # 属性
    # ------------------------------------------------------------------

    @property
    def running(self) -> bool:
        """定时下发线程是否在运行。"""
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    @property
    def interval(self) -> float:
        """节流周期（秒）。"""
        with self._lock:
            return self._interval

    @property
    def pending_count(self) -> int:
        """待合并信号种类数。"""
        with self._lock:
            return len(self._pending)

    def set_sink(self, sink: Callable[[dict], Any]) -> None:
        """设置低频信号出口（业务层获取输入信号）。"""
        with self._lock:
            self._sink = sink

    def set_interval(self, interval: float) -> None:
        """设置节流周期（下次启动生效）。"""
        with self._lock:
            self._interval = max(interval, 1e-3)

    # ------------------------------------------------------------------
    # 高频事件进入（合并）
    # ------------------------------------------------------------------

    def push(self, signal: dict) -> bool:
        """高频事件进入：同 kind 合并为最新状态。"""
        kind = signal.get("kind")
        if kind is None:
            return False
        with self._lock:
            self._pending[kind] = dict(signal)
        return True

    # ------------------------------------------------------------------
    # 低频信号下发
    # ------------------------------------------------------------------

    def flush(self) -> int:
        """立即下发全部待合并低频信号，返回下发数量。"""
        with self._lock:
            pending, self._pending = self._pending, {}
            sink = self._sink
        count = 0
        if sink is not None:
            for signal in pending.values():
                sink(signal)
                count += 1
        if self._log_service is not None:
            self._log_service(
                {"event": "throttle_flush", "count": count, "ok": True}
            )
        return count

    # ------------------------------------------------------------------
    # 定时下发
    # ------------------------------------------------------------------

    def start(self, interval: float | None = None) -> None:
        """启动定时下发线程。"""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            if interval is not None:
                self._interval = max(interval, 1e-3)
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._loop,
                name="ortpss-throttle",
                daemon=True,
            )
            self._thread.start()

    def stop(self) -> None:
        """停止定时下发线程。"""
        with self._lock:
            thread, self._thread = self._thread, None
        if thread is not None:
            self._stop_event.set()
            thread.join(timeout=2.0)

    # ------------------------------------------------------------------
    # 内部
    # ------------------------------------------------------------------

    def _loop(self) -> None:
        """定时循环：按节流周期下发低频信号。"""
        while not self._stop_event.wait(self._interval):
            self.flush()

    def __repr__(self) -> str:
        with self._lock:
            return (
                f"ThrottleCoalescer(interval={self._interval}, "
                f"pending={len(self._pending)}, running={self._thread is not None and self._thread.is_alive()})"
            )

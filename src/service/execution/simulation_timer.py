"""仿真定时器 (SimulationTimer)。

周期仿真步进的定时触发源：
- 按固定节拍周期触发回调（仿真节拍）
- 支持启动 / 停止

对应架构关系：
- 仿真定时器 -> 周期仿真步进 : 定时触发
"""

from __future__ import annotations

import threading
from typing import Callable


class SimulationTimer:
    """仿真定时器：按固定节拍周期触发回调。"""

    def __init__(
        self,
        callback: Callable[[], None] | None = None,
        interval: float = 1.0,
        log_service: Callable[[dict], None] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._callback = callback
        self._interval = max(interval, 1e-3)
        self._log_service = log_service
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------------
    # 属性
    # ------------------------------------------------------------------

    @property
    def running(self) -> bool:
        """定时器是否在运行。"""
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    @property
    def interval(self) -> float:
        """当前节拍间隔（秒）。"""
        with self._lock:
            return self._interval

    def set_callback(self, callback: Callable[[], None]) -> None:
        """设置定时触发回调。"""
        with self._lock:
            self._callback = callback

    def set_interval(self, interval: float) -> None:
        """设置节拍间隔（下次启动生效）。"""
        with self._lock:
            self._interval = max(interval, 1e-3)

    # ------------------------------------------------------------------
    # 启停
    # ------------------------------------------------------------------

    def start(self, interval: float | None = None) -> None:
        """启动定时器。"""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            if interval is not None:
                self._interval = max(interval, 1e-3)
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._loop,
                name="ortpss-sim-timer",
                daemon=True,
            )
            self._thread.start()

    def stop(self) -> None:
        """停止定时器。"""
        with self._lock:
            thread, self._thread = self._thread, None
        if thread is not None:
            self._stop_event.set()
            thread.join(timeout=2.0)

    # ------------------------------------------------------------------
    # 内部
    # ------------------------------------------------------------------

    def _loop(self) -> None:
        """定时循环：等待 interval 后触发回调，直到收到停止信号。"""
        while not self._stop_event.wait(self._interval):
            with self._lock:
                callback = self._callback
            if callback is not None:
                callback()
        if self._log_service is not None:
            self._log_service({"event": "sim_timer_stop", "ok": True})

    def __repr__(self) -> str:
        with self._lock:
            return (
                f"SimulationTimer(interval={self._interval}, "
                f"running={self._thread is not None and self._thread.is_alive()})"
            )

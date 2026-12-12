"""周期仿真步进 (SimulationStep)。

周期仿真执行单元：
- 仿真定时器定时触发节拍
- 每个节拍经线程处理器异步执行一步仿真
- 支持手动步进 / 启停
- 仿真时间随步进递增

对应架构关系：
- 周期仿真步进 -> 线程处理器 : 异步仿真
- 仿真定时器 -> 周期仿真步进 : 定时触发
"""

from __future__ import annotations

import threading
from typing import Any, Callable

from .simulation_timer import SimulationTimer


class SimulationStep:
    """周期仿真步进：定时触发仿真节拍，经线程处理器异步执行。"""

    def __init__(
        self,
        thread_processor: Any | None = None,
        step_fn: Callable[[float, float], Any] | None = None,
        interval: float = 1.0,
        log_service: Callable[[dict], None] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._tp = thread_processor            # ThreadProcessor
        self._step_fn = step_fn or self._default_step
        self._log_service = log_service
        self._timer = SimulationTimer(
            callback=self._on_tick,
            interval=interval,
            log_service=log_service,
        )
        self._sim_time = 0.0      # 当前仿真时间
        self._dt = interval       # 步长（秒）
        self._step_count = 0      # 已执行步数

    # ------------------------------------------------------------------
    # 属性
    # ------------------------------------------------------------------

    @property
    def running(self) -> bool:
        """是否在周期运行。"""
        return self._timer.running

    @property
    def sim_time(self) -> float:
        """当前仿真时间。"""
        with self._lock:
            return self._sim_time

    @property
    def step_count(self) -> int:
        """已执行步数。"""
        with self._lock:
            return self._step_count

    def set_step_fn(self, step_fn: Callable[[float, float], Any]) -> None:
        """设置仿真步进函数：fn(sim_time, dt) -> 单步结果。"""
        with self._lock:
            self._step_fn = step_fn

    def set_interval(self, interval: float) -> None:
        """设置节拍间隔（下次启动生效）。"""
        with self._lock:
            self._dt = interval
        self._timer.set_interval(interval)

    # ------------------------------------------------------------------
    # 启停
    # ------------------------------------------------------------------

    def start(
        self,
        interval: float | None = None,
        step_fn: Callable[[float, float], Any] | None = None,
    ) -> None:
        """启动周期仿真。"""
        with self._lock:
            if step_fn is not None:
                self._step_fn = step_fn
            if interval is not None:
                self._dt = interval
        self._timer.start(interval=interval)

    def stop(self) -> None:
        """停止周期仿真。"""
        self._timer.stop()

    # ------------------------------------------------------------------
    # 步进
    # ------------------------------------------------------------------

    def step_once(self) -> Any:
        """手动步进一步（同步执行）。"""
        return self._run_step()

    def _on_tick(self) -> None:
        """定时触发：异步提交一步仿真。"""
        with self._lock:
            tp = self._tp
        if tp is None or not tp.running:
            return
        try:
            tp.submit(self._run_step)
        except RuntimeError:
            pass  # 线程处理器已停止

    def _run_step(self) -> Any:
        """执行一步仿真（线程内）。"""
        with self._lock:
            sim_time = self._sim_time
            dt = self._dt
            step_fn = self._step_fn
            self._sim_time += dt
            self._step_count += 1
        result = step_fn(sim_time, dt)
        if self._log_service is not None:
            self._log_service(
                {"event": "sim_step", "sim_time": sim_time, "ok": True}
            )
        return result

    @staticmethod
    def _default_step(sim_time: float, dt: float) -> None:
        """默认步进：仅推进时间，不执行具体计算。"""
        return None

    def __repr__(self) -> str:
        with self._lock:
            return (
                f"SimulationStep(sim_time={self._sim_time:.3f}, "
                f"steps={self._step_count}, running={self._timer.running})"
            )

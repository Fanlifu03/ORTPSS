"""输入交互器 (InputInteractor)。

汇总各类输入信号，统一处理：
- 接收按钮 / 文件 / 视口交互事件
- 低频事件（按钮）直接下发业务层
- 高频事件（文件 / 视口交互）送入高频节流器，节流合并为低频信号

对应架构关系：
- 按钮 -> 输入交互器 : 按钮信号
- 文件 -> 输入交互器 : 文件信号
- 视口交互 -> 输入交互器 : 视口鼠标事件
- 输入交互器 -> 高频节流器 : 高频事件（待节流）
- 高频节流器 -> 获取输入信号 : 低频信号
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

from .throttle_coalescer import ThrottleCoalescer


class InputInteractor:
    """输入交互器：统一处理各类输入信号。"""

    def __init__(
        self,
        throttle_coalescer: Any | None = None,
        sink: Callable[[dict], Any] | None = None,
        log_service: Callable[[dict], None] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._throttle = throttle_coalescer or ThrottleCoalescer(
            sink=sink, log_service=log_service
        )
        self._sink = sink                     # 低频信号出口（业务层）
        self._log_service = log_service

    def set_sink(self, sink: Callable[[dict], Any]) -> None:
        """设置低频信号出口（业务层获取输入信号）。"""
        with self._lock:
            self._sink = sink
        self._throttle.set_sink(sink)

    def set_throttle_coalescer(self, throttle_coalescer: Any) -> None:
        """设置高频节流器。"""
        with self._lock:
            self._throttle = throttle_coalescer

    @property
    def throttle(self) -> Any:
        """高频节流器。"""
        return self._throttle

    # ------------------------------------------------------------------
    # 事件入口（按钮 / 文件 / 视口交互 -> 输入交互器）
    # ------------------------------------------------------------------

    def handle_button(self, button_id: str, kind: str = "button", **payload: Any) -> bool:
        """按钮点击事件（低频，直通业务层）。

        按钮标识编码在 task_id 中（btn_<button_id>），
        不注入 UI 元数据，避免污染下游业务信号参数。
        """
        signal = {
            "task_id": f"btn_{button_id}",
            "kind": kind,
            **payload,
        }
        return self.emit_low_frequency(signal)

    def handle_file_open(
        self, path: str, file_type: str = "project", **payload: Any
    ) -> bool:
        """文件打开 / 导入事件（经高频节流器合并后进入业务层）。

        file_type 区分文件类型（stl / urdf / csv / project 等），
        业务层按类型分发处理。
        """
        signal = {
            "task_id": f"open_{path}",
            "kind": "file_open",
            "path": path,
            "file_type": file_type,
            **payload,
        }
        return self.emit_high_frequency(signal)

    def handle_file_save(self, path: str, **payload: Any) -> bool:
        """文件保存事件（经高频节流器合并后进入业务层）。"""
        signal = {
            "task_id": f"save_{path}",
            "kind": "file_save",
            "path": path,
            **payload,
        }
        return self.emit_high_frequency(signal)


    def handle_viewport(self, x: float, y: float, **payload: Any) -> bool:
        """视口交互事件（高频，经节流器合并）。"""
        signal = {
            "task_id": "viewport",
            "kind": "viewport",
            "x": x,
            "y": y,
            **payload,
        }
        return self.emit_high_frequency(signal)

    def handle_mouse_move(self, x: float, y: float, **payload: Any) -> bool:
        """视口鼠标移动（高频事件别名）。"""
        return self.handle_viewport(x, y, **payload)

    def handle_model_transform(
        self, block_name: str, matrix: list[float], **payload: Any
    ) -> bool:
        """模型位姿变换请求（低频直通，离散动作）。

        业务层转发服务调度器，服务层模型位姿模块单任务读-变-写
        （apply_transform + 重算 PCA + 重渲染）。
        """
        signal = {
            "task_id": f"mtransform_{time.monotonic_ns()}",
            "kind": "model_transform",
            "block_name": block_name,
            "matrix": [float(v) for v in matrix],
            **payload,
        }
        return self.emit_low_frequency(signal)

    def handle_resource_monitor(self, **payload: Any) -> bool:
        """资源监控快照请求（高频，经节流器合并）。

        面板周期发起；业务层转发服务调度器，服务层资源管理器生成快照，
        沿成果通路（显示模块 -> 成果调度器 -> 输出交互器）推送回 GUI。
        """
        signal = {
            "task_id": f"resmon_{time.monotonic_ns()}",
            "kind": "resource_monitor",
            **payload,
        }
        return self.emit_high_frequency(signal)

    def handle_display(self, block_name: str, path: str, **payload: Any) -> bool:
        """显示取数请求（低频直通，离散动作）。

        业务层转发服务调度器，服务层从动态内存读取后沿成果通路回传
        （如三位球功能读取 pca 标签）。
        """
        signal = {
            "task_id": f"display_{path}_{time.monotonic_ns()}",
            "kind": "display",
            "block_name": block_name,
            "path": path,
            **payload,
        }
        return self.emit_low_frequency(signal)

    # ------------------------------------------------------------------
    # 通用发射
    # ------------------------------------------------------------------

    def emit_low_frequency(self, signal: dict) -> bool:
        """低频信号直通业务层。"""
        with self._lock:
            sink = self._sink
        if sink is None:
            return False
        ok = bool(sink(signal))
        if self._log_service is not None:
            self._log_service(
                {"event": "input_low", "kind": signal.get("kind"), "ok": ok}
            )
        return ok

    def emit_high_frequency(self, signal: dict) -> bool:
        """高频事件送入节流器。"""
        return self._throttle.push(signal)

    def __repr__(self) -> str:
        with self._lock:
            return (
                f"InputInteractor(sink={'set' if self._sink else 'none'}, "
                f"throttle={self._throttle!r})"
            )

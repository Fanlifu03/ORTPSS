"""视口交互 (ViewportInteraction)。

捕获 3D 视口鼠标事件（pyvistaqt），转发到输入交互器。
- 视口点击 / 移动 / 键盘事件均为高频事件，经输入交互器节流合并
- 提供可选的 pyvistaqt Plotter 绑定（惰性导入，不影响无 GUI 环境）

对应架构关系：
- 视口交互 -> 输入交互器 : 视口鼠标事件
"""

from __future__ import annotations

import threading
from typing import Any, Callable


class ViewportInteraction:
    """视口交互：3D 视口事件捕获。"""

    def __init__(
        self,
        input_interactor: Any | None = None,
        log_service: Callable[[dict], None] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._interactor = input_interactor   # InputInteractor
        self._log_service = log_service
        self._plotter: Any | None = None      # pyvistaqt Plotter（可选）

    def set_input_interactor(self, input_interactor: Any) -> None:
        """设置输入交互器。"""
        with self._lock:
            self._interactor = input_interactor

    # ------------------------------------------------------------------
    # 视口事件（高频）
    # ------------------------------------------------------------------

    def on_mouse_click(self, x: float, y: float, button: str = "left", **payload: Any) -> bool:
        """视口鼠标点击事件。"""
        return self._emit(x, y, event="click", button=button, **payload)

    def on_mouse_move(self, x: float, y: float, **payload: Any) -> bool:
        """视口鼠标移动事件。"""
        return self._emit(x, y, event="move", **payload)

    def on_key(self, key: str, **payload: Any) -> bool:
        """视口键盘事件。"""
        with self._lock:
            interactor = self._interactor
        if interactor is None:
            return False
        signal = {"task_id": "viewport_key", "kind": "viewport", "event": "key", "key": key, **payload}
        ok = interactor.emit_high_frequency(signal)
        if self._log_service is not None:
            self._log_service({"event": "viewport_key", "key": key, "ok": ok})
        return ok

    # ------------------------------------------------------------------
    # pyvistaqt Plotter 绑定（可选）
    # ------------------------------------------------------------------

    def bind_plotter(self, plotter: Any) -> None:
        """绑定 pyvistaqt Plotter，挂接交互回调（GUI 环境使用）。"""
        self._plotter = plotter
        # 惰性导入：仅在实际绑定 plotter 时尝试
        try:
            plotter.enable_trackball_style()
            plotter.add_key_event("q", lambda: self.on_key("q"))
        except Exception:  # noqa: BLE001
            pass  # 无 GUI / 旧版 API 时静默跳过

    # ------------------------------------------------------------------
    # 内部
    # ------------------------------------------------------------------

    def _emit(self, x: float, y: float, event: str, **payload: Any) -> bool:
        with self._lock:
            interactor = self._interactor
        if interactor is None:
            return False
        signal = {
            "task_id": "viewport",
            "kind": "viewport",
            "event": event,
            "x": x,
            "y": y,
            **payload,
        }
        ok = interactor.emit_high_frequency(signal)
        if self._log_service is not None:
            self._log_service(
                {"event": "viewport", "x": x, "y": y, "ok": ok}
            )
        return ok

    def __repr__(self) -> str:
        with self._lock:
            return f"ViewportInteraction(interactor={'set' if self._interactor else 'none'})"

"""显示 (Display)。

3D 视口 / 界面显示成果：
- 接收输出交互器分发的显示内容
- 通过渲染回调实际展示（可绑定 pyvistaqt 视口，惰性导入）

对应架构关系：
- 输出交互器 -> 显示 : 显示信号
"""

from __future__ import annotations

import threading
from typing import Any, Callable


class Display:
    """显示：成果内容展示。"""

    def __init__(
        self,
        sink: Callable[[Any], None] | None = None,
        log_service: Callable[[dict], None] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._sink = sink                     # 实际渲染回调
        self._log_service = log_service
        self._shown_count = 0

    def set_sink(self, sink: Callable[[Any], None]) -> None:
        """设置渲染回调（可绑定 GUI / pyvistaqt 视口）。"""
        with self._lock:
            self._sink = sink

    @property
    def shown_count(self) -> int:
        """已展示次数。"""
        with self._lock:
            return self._shown_count

    # ------------------------------------------------------------------
    # 展示
    # ------------------------------------------------------------------

    def show(self, content: Any) -> bool:
        """展示成果内容。"""
        with self._lock:
            self._shown_count += 1
            sink = self._sink
        if sink is not None:
            sink(content)
        if self._log_service is not None:
            self._log_service({"event": "display_show", "ok": True})
        return True

    # ------------------------------------------------------------------
    # pyvistaqt 视口绑定（可选，GUI 环境使用）
    # ------------------------------------------------------------------

    def bind_plotter(self, plotter: Any) -> None:
        """绑定 pyvistaqt Plotter：将内容绘制到视口。"""
        def _render(content: Any) -> None:
            try:
                plotter.add_mesh(content, name="result", reset_camera=False)
                plotter.render()
            except Exception:  # noqa: BLE001
                pass  # 非网格数据 / 无 GUI 时静默跳过

        self.set_sink(_render)

    def __repr__(self) -> str:
        with self._lock:
            return f"Display(sink={'set' if self._sink else 'none'}, shown={self._shown_count})"

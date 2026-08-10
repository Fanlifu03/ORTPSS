"""按钮 (Button)。

捕获按钮点击信号，转发到输入交互器。
支持绑定自定义业务信号（kind）与载荷（payload），
便于按钮直接触发业务层任务（如启动仿真、分配内存等）。

对应架构关系：
- 按钮 -> 输入交互器 : 按钮信号
"""

from __future__ import annotations

import threading
from typing import Any, Callable


class Button:
    """按钮：捕获点击信号。"""

    def __init__(
        self,
        button_id: str,
        kind: str = "button",
        payload: dict | None = None,
        input_interactor: Any | None = None,
        label: str | None = None,
        log_service: Callable[[dict], None] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._id = button_id
        self._kind = kind                     # 触发的业务信号类型
        self._payload = dict(payload or {})   # 附带参数
        self._interactor = input_interactor   # InputInteractor
        self._label = label or button_id
        self._log_service = log_service
        self._click_count = 0

    # ------------------------------------------------------------------
    # 属性
    # ------------------------------------------------------------------

    @property
    def button_id(self) -> str:
        """按钮标识。"""
        return self._id

    @property
    def label(self) -> str:
        """按钮显示文本。"""
        return self._label

    @property
    def kind(self) -> str:
        """触发的业务信号类型。"""
        return self._kind

    @property
    def click_count(self) -> int:
        """点击次数。"""
        with self._lock:
            return self._click_count

    def set_input_interactor(self, input_interactor: Any) -> None:
        """设置输入交互器。"""
        with self._lock:
            self._interactor = input_interactor

    # ------------------------------------------------------------------
    # 点击
    # ------------------------------------------------------------------

    def click(self) -> bool:
        """触发点击事件，转发到输入交互器。"""
        with self._lock:
            self._click_count += 1
            interactor = self._interactor
        if interactor is None:
            return False
        ok = interactor.handle_button(self._id, kind=self._kind, **self._payload)
        if self._log_service is not None:
            self._log_service(
                {"event": "button_click", "button": self._id, "ok": ok}
            )
        return ok

    def __repr__(self) -> str:
        with self._lock:
            return f"Button(id={self._id!r}, kind={self._kind!r}, clicks={self._click_count})"

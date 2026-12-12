"""成果调度器 (ResultScheduler)。

接收服务层（显示模块）返回的数据，向交互层（输出交互器）输出内容：
- 显示模块 -> 成果调度器 : 返回数据
- 成果调度器 -> 输出交互器 : 输出内容
"""

from __future__ import annotations

import threading
from typing import Any, Callable


class ResultScheduler:
    """成果调度器：成果数据出口。"""

    def __init__(
        self,
        log_service: Callable[[dict], None] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._output_interactor: Any | None = None   # 交互层输出交互器
        self._log_service = log_service

    def set_output_interactor(self, output_interactor: Any) -> None:
        """设置交互层输出交互器。"""
        with self._lock:
            self._output_interactor = output_interactor

    # ------------------------------------------------------------------
    # 接收显示模块返回数据
    # ------------------------------------------------------------------

    def on_result(self, data: Any) -> None:
        """接收服务层显示模块返回的数据，输出到交互层。"""
        self.output(data)

    # ------------------------------------------------------------------
    # 输出内容（业务层 -> 交互层）
    # ------------------------------------------------------------------

    def output(self, content: Any) -> bool:
        """向输出交互器输出内容。"""
        with self._lock:
            oi = self._output_interactor
        if oi is None:
            return False
        oi.output(content)
        if self._log_service is not None:
            self._log_service({"event": "result_output", "ok": True})
        return True

    def __repr__(self) -> str:
        with self._lock:
            return f"ResultScheduler(oi={'set' if self._output_interactor else 'none'})"

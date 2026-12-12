"""获取输入信号 (SignalAcquisition)。

业务调度器子组件：
- 接收交互层（高频节流器）的低频信号
- 将信号分发到模块交互

对应架构关系：
- 高频节流器 -> 获取输入信号 : 低频信号
- 获取输入信号 -> 模块交互 : 信号分发
"""

from __future__ import annotations

import threading
from typing import Any, Callable


class SignalAcquisition:
    """获取输入信号：业务层输入入口。"""

    def __init__(
        self,
        module_interaction: Any | None = None,
        log_service: Callable[[dict], None] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._interaction = module_interaction   # ModuleInteraction
        self._log_service = log_service

    def set_module_interaction(self, module_interaction: Any) -> None:
        """设置模块交互。"""
        with self._lock:
            self._interaction = module_interaction

    # ------------------------------------------------------------------
    # 接收低频信号（交互层 -> 业务层）
    # ------------------------------------------------------------------

    def receive(self, signal: dict) -> bool:
        """接收交互层低频信号，分发到模块交互。

        signal 约定：{"task_id": ..., "kind": ..., 其它参数...}
        """
        with self._lock:
            interaction = self._interaction
        if interaction is None:
            return False
        ok = interaction.dispatch(signal)
        if self._log_service is not None:
            self._log_service(
                {"event": "signal_in", "kind": signal.get("kind"), "ok": ok}
            )
        return ok

    # 语义别名：接收低频信号
    receive_low_frequency = receive

    def __repr__(self) -> str:
        with self._lock:
            return f"SignalAcquisition(interaction={'set' if self._interaction else 'none'})"

"""功能设置 (FunctionConfig)。

功能业务模块：
- 业务功能配置的持有与修改
- 向模块交互传递信号 / 取消信号
- 配置快照经模块交互提交

对应架构关系：
- 功能设置 -> 模块交互 : 传递信号 / 取消信号
- 功能设置UI -> 功能设置 : 界面操作（修改配置）
"""

from __future__ import annotations

import threading
from copy import deepcopy
from typing import Any, Callable


class FunctionConfig:
    """功能设置：持有配置快照并提交变更。"""

    def __init__(
        self,
        module_interaction: Any | None = None,
        default_config: dict | None = None,
        log_service: Callable[[dict], None] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._interaction = module_interaction    # ModuleInteraction
        self._log_service = log_service
        self._config: dict[str, Any] = deepcopy(dict(default_config or {}))

    def set_module_interaction(self, module_interaction: Any) -> None:
        """设置模块交互。"""
        with self._lock:
            self._interaction = module_interaction

    # ------------------------------------------------------------------
    # 配置读写
    # ------------------------------------------------------------------

    def get_config(self) -> dict:
        """返回当前配置副本。"""
        with self._lock:
            return deepcopy(self._config)

    def get(self, key: str, default: Any = None) -> Any:
        """读取单项配置。"""
        with self._lock:
            if key not in self._config:
                return default
            return deepcopy(self._config[key])

    def set_config(self, config: dict) -> None:
        """更新本地配置快照（不主动提交）。"""
        with self._lock:
            self._config.update(deepcopy(config))

    def apply(self, config: dict | None = None) -> bool:
        """提交配置快照：更新本地并经模块交互下发。"""
        with self._lock:
            if config is not None:
                self._config.update(deepcopy(config))
            snapshot = deepcopy(self._config)
            interaction = self._interaction
        if interaction is None:
            return False
        ok = interaction.push_config(snapshot)
        if self._log_service is not None:
            self._log_service({"event": "config_apply", "ok": ok})
        return ok

    # ------------------------------------------------------------------
    # 传递信号 / 取消信号（功能设置 -> 模块交互）
    # ------------------------------------------------------------------

    def send(self, task_id: str, kind: str, **params: Any) -> bool:
        """传递信号到模块交互。"""
        with self._lock:
            interaction = self._interaction
        if interaction is None:
            return False
        return interaction.forward(task_id, kind, **params)

    def cancel(self, task_id: str) -> bool:
        """取消任务。"""
        with self._lock:
            interaction = self._interaction
        if interaction is None:
            return False
        return interaction.forward(task_id, "cancel")

    def __repr__(self) -> str:
        with self._lock:
            return f"FunctionConfig(keys={sorted(self._config)})"

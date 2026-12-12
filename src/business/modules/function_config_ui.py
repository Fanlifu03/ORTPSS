"""功能设置UI (FunctionConfigUI)。

功能业务模块：
- 展示激活 / 进度 / 失败错误
- 通过界面操作修改功能设置

对应架构关系：
- 模块交互 -> 功能设置UI : 激活 / 进度 / 失败错误
- 功能设置UI -> 功能设置 : 界面操作（修改配置）
"""

from __future__ import annotations

import threading
from typing import Any, Callable


class FunctionConfigUI:
    """功能设置UI：状态展示与界面操作入口。"""

    def __init__(
        self,
        function_config: Any | None = None,
        log_service: Callable[[dict], None] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._config = function_config              # FunctionConfig
        self._log_service = log_service
        self._activated: dict[str, bool] = {}       # 功能激活状态
        self._progress: dict[str, float] = {}       # 任务进度
        self._errors: dict[str, str] = {}           # 任务错误

    def set_function_config(self, function_config: Any) -> None:
        """设置功能设置。"""
        with self._lock:
            self._config = function_config

    # ------------------------------------------------------------------
    # 激活 / 进度 / 失败错误展示（模块交互 -> 功能设置UI）
    # ------------------------------------------------------------------

    def set_activated(self, name: str, activated: bool) -> None:
        """设置功能激活状态。"""
        with self._lock:
            self._activated[name] = activated

    def show_progress(self, task_id: str, progress: float) -> None:
        """展示任务进度。"""
        with self._lock:
            self._progress[task_id] = progress

    def show_error(self, task_id: str, error: BaseException) -> None:
        """展示任务失败错误。"""
        with self._lock:
            self._errors[task_id] = str(error)

    # ------------------------------------------------------------------
    # 界面操作（功能设置UI -> 功能设置）
    # ------------------------------------------------------------------

    def modify_config(self, config: dict) -> bool:
        """界面操作：修改并提交功能设置快照。"""
        with self._lock:
            fc = self._config
        if fc is None:
            return False
        ok = fc.apply(config)
        if self._log_service is not None:
            self._log_service({"event": "ui_modify_config", "ok": ok})
        return ok

    # ------------------------------------------------------------------
    # 状态快照
    # ------------------------------------------------------------------

    def snapshot(self) -> dict:
        """返回 UI 状态快照（激活 / 进度 / 错误）。"""
        with self._lock:
            return {
                "activated": dict(self._activated),
                "progress": dict(self._progress),
                "errors": dict(self._errors),
            }

    def __repr__(self) -> str:
        with self._lock:
            return (
                f"FunctionConfigUI(activated={len(self._activated)}, "
                f"progress={len(self._progress)}, errors={len(self._errors)})"
            )

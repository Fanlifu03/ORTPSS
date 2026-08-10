"""文件 (FileHandler)。

捕获文件打开 / 保存信号，转发到输入交互器。

对应架构关系：
- 文件 -> 输入交互器 : 文件信号
"""

from __future__ import annotations

import threading
from typing import Any, Callable


class FileHandler:
    """文件：文件打开 / 保存信号入口。"""

    def __init__(
        self,
        input_interactor: Any | None = None,
        log_service: Callable[[dict], None] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._interactor = input_interactor   # InputInteractor
        self._log_service = log_service

    def set_input_interactor(self, input_interactor: Any) -> None:
        """设置输入交互器。"""
        with self._lock:
            self._interactor = input_interactor

    # ------------------------------------------------------------------
    # 打开 / 保存
    # ------------------------------------------------------------------

    def open_file(
        self, path: str, file_type: str = "project", **payload: Any
    ) -> bool:
        """文件打开 / 导入信号（统一入口）。

        file_type 区分文件类型（stl / urdf / csv / project 等），
        业务层按类型分发处理。
        """
        with self._lock:
            interactor = self._interactor
        if interactor is None:
            return False
        ok = interactor.handle_file_open(path, file_type=file_type, **payload)
        if self._log_service is not None:
            self._log_service(
                {"event": "file_open", "path": path, "file_type": file_type, "ok": ok}
            )
        return ok

    def save_file(self, path: str, **payload: Any) -> bool:
        """文件保存信号（工程持久化链路入口）。"""
        with self._lock:
            interactor = self._interactor
        if interactor is None:
            return False
        ok = interactor.handle_file_save(path, **payload)
        if self._log_service is not None:
            self._log_service(
                {"event": "file_save", "path": path, "ok": ok}
            )
        return ok

    def __repr__(self) -> str:
        with self._lock:
            return f"FileHandler(interactor={'set' if self._interactor else 'none'})"

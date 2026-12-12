"""文件 (FileWriter)。

成果写入文件（工程文件持久化）：
- write：将成果内容序列化写入文件（JSON）
- read：读取文件（工程加载链路配合使用）

对应架构关系：
- 输出交互器 -> 文件 : 文件信号（写入）
- 加载链路：文件 -> 输入 -> 业务调度器 -> 服务管理器 -> 写入模块 -> 内存
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any, Callable


def _default_serializer(obj: Any) -> Any:
    """JSON 兜底序列化：非标准类型转为字符串。"""
    return str(obj)


class FileWriter:
    """文件：成果持久化读写。"""

    def __init__(
        self,
        log_service: Callable[[dict], None] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._log_service = log_service
        self._write_count = 0

    @property
    def write_count(self) -> int:
        """已写入文件次数。"""
        with self._lock:
            return self._write_count

    # ------------------------------------------------------------------
    # 写入
    # ------------------------------------------------------------------

    def write(self, path: str, content: Any) -> bool:
        """将成果内容序列化写入文件。"""
        try:
            data = json.dumps(content, default=_default_serializer, ensure_ascii=False)
            p = Path(path)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(data, encoding="utf-8")
        except Exception as e:  # noqa: BLE001
            if self._log_service is not None:
                self._log_service({"event": "file_write", "path": path, "ok": False})
            raise
        with self._lock:
            self._write_count += 1
        if self._log_service is not None:
            self._log_service({"event": "file_write", "path": path, "ok": True})
        return True

    # ------------------------------------------------------------------
    # 读取
    # ------------------------------------------------------------------

    def read(self, path: str) -> Any:
        """读取文件内容（JSON 反序列化）。"""
        p = Path(path)
        data = p.read_text(encoding="utf-8")
        content = json.loads(data)
        if self._log_service is not None:
            self._log_service({"event": "file_read", "path": path, "ok": True})
        return content

    # 语义别名
    write_json = write
    read_json = read

    def __repr__(self) -> str:
        with self._lock:
            return f"FileWriter(writes={self._write_count})"

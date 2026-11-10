"""历史管理器 (HistoryManager)。

记录动态内存块的修改情况，支持历史读取与撤销 / 重做：
- 修改日志：记录全部修改（块名 / 路径 / 旧值 / 新值 / 版本 / 序号）
- 撤销栈 / 重做栈：支持撤销与重做
- 线程安全
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Any


@dataclass
class ChangeRecord:
    """单次修改记录。"""

    block_name: str      # 内存块名称
    path: str            # 标签路径
    old_value: Any = None  # 旧值
    new_value: Any = None  # 新值
    version: int = 0       # 写入后的版本号
    seq: int = 0           # 记录序号（自增）


class HistoryManager:
    """历史管理器：记录修改，支持撤销 / 重做与历史读取。"""

    def __init__(self, max_history: int | None = None) -> None:
        self._lock = threading.RLock()
        self._records: list[ChangeRecord] = []      # 修改日志（全部）
        self._undo_stack: list[ChangeRecord] = []   # 撤销栈
        self._redo_stack: list[ChangeRecord] = []   # 重做栈
        self._seq = 0
        self._max_history = max_history

    # ------------------------------------------------------------------
    # 记录修改
    # ------------------------------------------------------------------

    def record_change(
        self,
        block_name: str,
        path: str,
        old_value: Any = None,
        new_value: Any = None,
        version: int = 0,
    ) -> ChangeRecord:
        """构造并记录一次修改，返回该记录。"""
        with self._lock:
            self._seq += 1
            record = ChangeRecord(
                block_name=block_name,
                path=path,
                old_value=old_value,
                new_value=new_value,
                version=version,
                seq=self._seq,
            )
            self._append(record)
            return record

    def record(self, change: ChangeRecord) -> None:
        """记录一次修改（由变更记录器调用）。"""
        with self._lock:
            self._seq += 1
            change.seq = self._seq
            self._append(change)

    def _append(self, record: ChangeRecord) -> None:
        self._records.append(record)
        self._undo_stack.append(record)
        self._redo_stack.clear()  # 新修改使重做失效
        if self._max_history is not None:
            while len(self._records) > self._max_history:
                self._records.pop(0)
            while len(self._undo_stack) > self._max_history:
                self._undo_stack.pop(0)

    # ------------------------------------------------------------------
    # 历史读取
    # ------------------------------------------------------------------

    def records(self) -> list[ChangeRecord]:
        """返回全部修改记录副本。"""
        with self._lock:
            return list(self._records)

    def last_record(self) -> ChangeRecord | None:
        """返回最近一条修改记录。"""
        with self._lock:
            return self._records[-1] if self._records else None

    def records_for_block(self, block_name: str) -> list[ChangeRecord]:
        """返回指定内存块的修改记录。"""
        with self._lock:
            return [r for r in self._records if r.block_name == block_name]

    def record_at(self, index: int) -> ChangeRecord | None:
        """按下标返回修改记录；越界返回 None。"""
        with self._lock:
            try:
                return self._records[index]
            except IndexError:
                return None

    def __len__(self) -> int:
        """修改记录总数。"""
        with self._lock:
            return len(self._records)

    # ------------------------------------------------------------------
    # 撤销 / 重做
    # ------------------------------------------------------------------

    def can_undo(self) -> bool:
        """是否可撤销。"""
        with self._lock:
            return bool(self._undo_stack)

    def can_redo(self) -> bool:
        """是否可重做。"""
        with self._lock:
            return bool(self._redo_stack)

    def peek_undo(self) -> ChangeRecord | None:
        with self._lock:
            return self._undo_stack[-1] if self._undo_stack else None

    def peek_redo(self) -> ChangeRecord | None:
        with self._lock:
            return self._redo_stack[-1] if self._redo_stack else None

    def undo(self) -> ChangeRecord | None:
        """撤销：弹出最近修改记录（调用方据此恢复旧值）。"""
        with self._lock:
            if not self._undo_stack:
                return None
            record = self._undo_stack.pop()
            self._redo_stack.append(record)
            return record

    def redo(self) -> ChangeRecord | None:
        """重做：重新应用被撤销的修改（调用方据此应用新值）。"""
        with self._lock:
            if not self._redo_stack:
                return None
            record = self._redo_stack.pop()
            self._undo_stack.append(record)
            return record

    def clear(self) -> None:
        """清空全部历史。"""
        with self._lock:
            self._records.clear()
            self._undo_stack.clear()
            self._redo_stack.clear()

    def __repr__(self) -> str:
        with self._lock:
            return (
                f"HistoryManager(records={len(self._records)}, "
                f"undo={len(self._undo_stack)}, redo={len(self._redo_stack)})"
            )

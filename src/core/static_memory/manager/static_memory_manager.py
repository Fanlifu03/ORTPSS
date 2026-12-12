"""静态内存管理器 (StaticMemoryManager)。

管理静态内存块，为动态内存管理器等访问者提供「申请同意 / 同意」机制，
并可经同意后读取静态内存块中的共享数据。

对应架构关系：
- 静态内存管理器 -> 动态内存管理器 : 同意（授予访问）
- 静态内存管理器 -> 静态内存块   : 读取数据
"""

from __future__ import annotations

import threading
from typing import Any

from ..block.static_memory_block import StaticMemoryBlock

_DEFAULT_BLOCK = "default"


class StaticMemoryManager:
    """静态内存管理器：管理多个静态内存块，并提供访问同意机制。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._blocks: dict[str, StaticMemoryBlock] = {
            _DEFAULT_BLOCK: StaticMemoryBlock(_DEFAULT_BLOCK)
        }
        # 已授予访问权的访问者集合
        self._granted: set[str] = set()

    # ------------------------------------------------------------------
    # 内存块管理
    # ------------------------------------------------------------------

    def create_block(self, name: str) -> StaticMemoryBlock:
        """创建并注册静态内存块。"""
        with self._lock:
            block = StaticMemoryBlock(name)
            self._blocks[name] = block
            return block

    def register_block(self, name: str, block: StaticMemoryBlock) -> None:
        """注册外部创建的静态内存块。"""
        with self._lock:
            self._blocks[name] = block

    def get_block(self, name: str = _DEFAULT_BLOCK) -> StaticMemoryBlock | None:
        """获取静态内存块；不存在时返回 None。"""
        with self._lock:
            return self._blocks.get(name)

    def remove_block(self, name: str) -> bool:
        """移除静态内存块；default 块不可移除。"""
        with self._lock:
            if name == _DEFAULT_BLOCK:
                return False
            return self._blocks.pop(name, None) is not None

    def block_names(self) -> list[str]:
        """返回全部内存块名称。"""
        with self._lock:
            return list(self._blocks.keys())

    # ------------------------------------------------------------------
    # 访问同意（申请同意 / 同意）
    # ------------------------------------------------------------------

    def request_access(self, requester: str) -> bool:
        """访问者申请同意访问静态内存。"""
        with self._lock:
            # 当前实现：直接授予；后续可扩展为令牌 / 许可机制
            self._granted.add(requester)
            return True

    def grant_access(self, requester: str) -> bool:
        """授予访问同意（由静态内存管理器同意）。"""
        return self.request_access(requester)

    def revoke_access(self, requester: str) -> None:
        """撤销访问同意。"""
        with self._lock:
            self._granted.discard(requester)

    def has_access(self, requester: str) -> bool:
        """判断访问者是否已获同意。"""
        with self._lock:
            return requester in self._granted

    # ------------------------------------------------------------------
    # 数据访问（经同意后读取静态内存块）
    # ------------------------------------------------------------------

    def read_data(
        self,
        requester: str,
        key: str,
        default: Any = None,
        block_name: str = _DEFAULT_BLOCK,
    ) -> Any:
        """经同意后从静态内存块读取数据。

        访问者必须先获得同意（request_access / grant_access）。
        """
        if not self.has_access(requester):
            raise PermissionError(f"access denied for requester: {requester!r}")
        block = self.get_block(block_name)
        if block is None:
            raise KeyError(f"static memory block not found: {block_name!r}")
        return block.get(key, default)

    def write_data(
        self,
        requester: str,
        key: str,
        value: Any,
        block_name: str = _DEFAULT_BLOCK,
    ) -> None:
        """经同意后向静态内存块写入数据。

        访问者必须先获得同意（request_access / grant_access）。
        """
        if not self.has_access(requester):
            raise PermissionError(f"access denied for requester: {requester!r}")
        block = self.get_block(block_name)
        if block is None:
            raise KeyError(f"static memory block not found: {block_name!r}")
        block.set(key, value)

    def __repr__(self) -> str:
        with self._lock:
            return (
                f"StaticMemoryManager(blocks={len(self._blocks)}, "
                f"granted={len(self._granted)})"
            )

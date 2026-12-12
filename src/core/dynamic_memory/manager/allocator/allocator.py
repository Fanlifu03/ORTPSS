"""分配器 (Allocator)。

响应外部动态内存管理器的分配请求，创建动态内存块。
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any


def _default_block_factory(name: str) -> Any:
    """默认块工厂：延迟导入动态内存块实现。"""
    from ...block.dynamic_memory_block import DynamicMemoryBlock

    return DynamicMemoryBlock(name)


class Allocator:
    """分配器：创建动态内存块。"""

    def __init__(self, block_factory: Callable[[str], Any] | None = None) -> None:
        self._lock = threading.RLock()
        self._block_factory = block_factory or _default_block_factory

    def allocate(self, name: str) -> Any:
        """创建并返回一个动态内存块。"""
        with self._lock:
            return self._block_factory(name)

    def __repr__(self) -> str:
        return "Allocator()"

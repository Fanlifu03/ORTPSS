"""静态内存包 (static_memory)。

包含：
- StaticMemoryBlock: 静态内存块（数据存储单元）
- StaticMemoryManager: 静态内存管理器（管理块 + 访问同意）
"""

from .block.static_memory_block import StaticMemoryBlock
from .manager.static_memory_manager import StaticMemoryManager

__all__ = ["StaticMemoryBlock", "StaticMemoryManager"]

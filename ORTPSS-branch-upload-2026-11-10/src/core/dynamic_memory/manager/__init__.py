"""动态内存管理器 (DynamicMemoryManager)。

组合各功能子组件：
- allocator: 分配器
- deallocator: 释放器
- permit_manager: 许可管理器
- static_access: 静态内存访问
- change_recorder: 旧接口，未装配（已弃用）
- notify_signal: 分配完成通知
"""

from .allocator import Allocator
from .deallocator import Deallocator
from .dynamic_memory_manager import DynamicMemoryManager
from .notify_signal import NotifySignal
from .permit_manager import PermitManager
from .static_access import StaticAccess

__all__ = [
    "Allocator",
    "Deallocator",
    "PermitManager",
    "StaticAccess",
    "NotifySignal",
    "DynamicMemoryManager",
]

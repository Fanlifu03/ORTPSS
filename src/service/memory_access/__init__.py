"""内存访问模块 (MemoryAccessModule)。

服务层内存访问组件：
- memory_read_module: 内存读取模块
- memory_write_module: 内存写入模块
- resource_manager: 资源管理器（resource_manager/ 文件夹：门面 + 监控器；监控 UI 在交互层 gui/，快照经业务层信号请求）
- display_module: 显示模块
"""

from .display_module import DisplayModule
from .memory_read_module import MemoryReadModule
from .memory_write_module import MemoryWriteModule
from .resource_manager import ResourceManager

__all__ = [
    "MemoryReadModule",
    "MemoryWriteModule",
    "ResourceManager",
    "DisplayModule",
]

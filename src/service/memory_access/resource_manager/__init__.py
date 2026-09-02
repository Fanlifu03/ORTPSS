"""资源管理器包 (resource_manager)。

资源管理器按职责拆分为子组件，统一组合在门面下：
- allocator: 分配器（经内存写入模块分配动态内存块）
- releaser: 释放器（经内存写入模块释放动态内存块）
- monitor: 监控器（经内存读取模块读取数据，用于监控）
- resource_manager: 资源管理器（门面，对外接口保持不变）
"""

from .allocator import Allocator
from .monitor import Monitor
from .releaser import Releaser
from .resource_manager import ResourceManager

__all__ = ["ResourceManager", "Allocator", "Releaser", "Monitor"]

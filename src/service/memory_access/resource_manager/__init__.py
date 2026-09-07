"""资源管理器包 (resource_manager)。

自包含的动态内存监控功能（不与上层交流，只向下读取）：
- monitor: 监控器（经内存读取模块读取块内数据）
- resource_manager: 资源管理器（门面：monitor / snapshot / create_panel）
- resource_monitor_panel: 资源监控面板（自包含 UI，create_panel 惰性加载）

块分配不经本包（服务管理器经外部动态内存管理器任务化下发）；
释放由核心层动态内存管理器提供。
"""

from .monitor import Monitor
from .resource_manager import ResourceManager

__all__ = ["ResourceManager", "Monitor"]

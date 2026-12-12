"""资源管理器包 (resource_manager)。

服务层动态内存监控（门面 + 监控器）：
- monitor: 监控器（经内存读取模块读取块内数据）
- resource_manager: 资源管理器（门面：monitor / snapshot）

监控 UI 在交互层（`interaction/gui/resource_monitor_panel`）：面板周期经
交互层 -> 业务层（resource_monitor 信号）请求快照，快照沿成果通路回传。
块分配不经本包（服务管理器经外部动态内存管理器任务化下发）；
释放由核心层动态内存管理器提供。
"""

from .monitor import Monitor
from .resource_manager import ResourceManager

__all__ = ["ResourceManager", "Monitor"]

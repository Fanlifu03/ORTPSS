"""一次性计算 (OneShotCompute) 子模块。

服务层执行模块中「计算模块 (ComputationModule)」下的一次性计算子模块：

- computation_module: 一次性计算（在线程处理器上异步执行一次，进度 / 错误回传）
- stl_import_module: STL 导入模块（trimesh 解析 + 分配内存块 + 写入 / 读回动态内存）

对应架构关系：
- 一次性计算 -> 线程处理器 : 异步计算
- STL 导入模块 -> 一次性计算 : 解析 STL（trimesh）
- STL 导入模块 -> 资源管理器 : 分配内存块
- STL 导入模块 -> 内存写入模块 : 写入解析数据（经线程处理器 + 许可）
"""

from .computation_module import ComputationModule
from .stl_import_module import StlImportModule

__all__ = [
    "ComputationModule",
    "StlImportModule",
]

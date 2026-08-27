"""执行模块 (ExecutionModule)。

服务层执行组件：
- thread_processor: 线程处理器（统一异步执行）
- computation_module: 计算模块（一次性计算）
- stl_import_module: STL 导入模块（一次性计算内解析 STL 并存入动态内存）
- simulation_timer: 仿真定时器
- simulation_step: 周期仿真步进
- network_hardware_comm: 网络 / 硬件通信模块
"""

from .computation_module import ComputationModule
from .network_hardware_comm import NetworkHardwareComm
from .simulation_step import SimulationStep
from .simulation_timer import SimulationTimer
from .stl_import_module import StlImportModule
from .thread_processor import ThreadProcessor

__all__ = [
    "ThreadProcessor",
    "ComputationModule",
    "StlImportModule",
    "SimulationTimer",
    "SimulationStep",
    "NetworkHardwareComm",
]

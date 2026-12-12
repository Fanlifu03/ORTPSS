"""功能业务模块 (Modules)。

业务功能模块：
- function_config: 功能设置
- function_config_ui: 功能设置UI
"""

from .function_config import FunctionConfig
from .function_config_ui import FunctionConfigUI

__all__ = [
    "FunctionConfig",
    "FunctionConfigUI",
]

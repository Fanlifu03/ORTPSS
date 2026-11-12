"""输入 (Input)。

交互层输入组件：
- input_interactor: 输入交互器
- throttle_coalescer: 高频节流器
"""

from .input_interactor import InputInteractor
from .throttle_coalescer import ThrottleCoalescer

__all__ = [
    "InputInteractor",
    "ThrottleCoalescer",
]

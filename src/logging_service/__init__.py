"""日志服务 (LoggingService)（层外横切服务）。

接收各层管理器发送的日志事件，实现一份日志看全局。
- 各层以 log_service 回调（Callable[[dict], None]）注入，本服务即该回调的实现
- 统一事件规范化（时间戳 / 级别 / 字段）
- 多输出目标：控制台 / 文件
- 过滤器与事件订阅
- 事件统计
- 线程安全
"""

from .logging_service import (
    DEBUG,
    ERROR,
    INFO,
    WARNING,
    LogRecord,
    LoggingService,
    json_formatter,
)

__all__ = [
    "DEBUG",
    "INFO",
    "WARNING",
    "ERROR",
    "LogRecord",
    "LoggingService",
    "json_formatter",
]

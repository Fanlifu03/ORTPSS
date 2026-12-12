"""日志服务 (LoggingService)。

层外横切服务：接收各层管理器发送的日志事件，实现一份日志看全局。

设计要点：
- 各层（核心区 / 服务层 / 业务层 / 交互层）均以 log_service 回调注入，
  本服务的 `__call__` 签名与回调一致（Callable[[dict], None]），可直接注入。
- 事件规范化：为每条事件附加时间戳并推断日志级别。
- 多输出目标：控制台（print）/ 文件（UTF-8 追加）。
- 过滤器：返回 False 的事件被丢弃。
- 噪音抑制：可配置噪音规则，命中的低价值事件（如节流器空转 flush）被静默，不输出也不计入统计。
- 事件订阅：按事件类型注册回调（用于统计 / 联动）。
- 事件统计：按事件与级别计数。
- 线程安全：所有操作经 RLock 保护。
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

# 日志级别
DEBUG = 10
INFO = 20
WARNING = 30
ERROR = 40

_LEVEL_NAMES = {
    DEBUG: "DEBUG",
    INFO: "INFO",
    WARNING: "WARNING",
    ERROR: "ERROR",
}

# 默认噪音规则：事件名 -> 条件谓词（接收事件字段 dict，返回 True 表示命中）。
# 命中的记录被静默（不输出、不计入统计）；predicate 为 None 表示该事件名全部静默。
_DEFAULT_NOISE_RULES: list[tuple[str, Callable[[dict], bool] | None]] = [
    # 高频节流器空转 flush（count=0，无待下发信号）无日志价值，静默
    ("throttle_flush", lambda fields: fields.get("count", 0) == 0),
]


def _infer_level(event: dict) -> int:
    """根据事件内容推断日志级别。

    优先级：显式 level 字段 > ok=False（error 为 ERROR，否则 WARNING）> 含错误字段 > INFO
    """
    if "level" in event:
        raw = event["level"]
        if isinstance(raw, int):
            return raw
        name = str(raw).upper()
        for level, label in _LEVEL_NAMES.items():
            if label == name:
                return level
    ok = event.get("ok", True)
    has_error = "error" in event or "errors" in event or "exception" in event
    if ok is False:
        return ERROR if has_error else WARNING
    if has_error:
        return ERROR
    return INFO


@dataclass
class LogRecord:
    """规范化后的日志记录。"""

    timestamp: float        # 时间戳（秒）
    level: int              # 级别
    event: str              # 事件类型
    fields: dict            # 附加字段
    message: str = ""       # 消息文本

    @property
    def level_name(self) -> str:
        """级别名称。"""
        return _LEVEL_NAMES.get(self.level, str(self.level))

    def format(self, formatter: Callable[[LogRecord], str] | None = None) -> str:
        """格式化日志文本。"""
        if formatter is not None:
            return formatter(self)
        return _default_format(self)


def _default_format(record: LogRecord) -> str:
    """默认文本格式：[时间][级别][事件] 字段列表。"""
    ts = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(record.timestamp))
    ms = int((record.timestamp % 1) * 1000)
    head = f"[{ts}.{ms:03d}][{record.level_name}][{record.event}]"
    parts = [f"{k}={v!r}" for k, v in record.fields.items()]
    if record.message:
        parts.append(record.message)
    body = " ".join(parts)
    return f"{head} {body}".rstrip()


def json_formatter(record: LogRecord) -> str:
    """JSON 行格式（便于机器解析）。"""
    payload = {
        "time": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(record.timestamp)),
        "level": record.level_name,
        "event": record.event,
        "fields": record.fields,
    }
    if record.message:
        payload["message"] = record.message
    return json.dumps(payload, ensure_ascii=False, default=str)


class LoggingService:
    """日志服务：层外横切，一份日志看全局。"""

    def __init__(
        self,
        level: int = INFO,
        console: bool = True,
        file_path: str | None = None,
        formatter: Callable[[LogRecord], str] | None = None,
        suppress_noise: bool = True,
    ) -> None:
        self._lock = threading.RLock()
        self._level = level
        self._formatter = formatter
        self._sinks: list[Callable[[str], None]] = []
        self._console_enabled = bool(console)
        self._file_path: str | None = None
        self._filters: list[Callable[[LogRecord], bool]] = []
        self._subscribers: dict[str, list[Callable[[LogRecord], None]]] = {}
        self._stats: dict[str, int] = {}          # event -> 计数
        self._level_stats: dict[str, int] = {}    # level_name -> 计数
        self._record_count = 0
        self._closed = False
        # 噪音抑制规则：命中的低价值事件被静默（不输出、不计入统计）
        self._noise_rules: list[tuple[str, Callable[[dict], bool] | None]] = []
        if suppress_noise:
            self._noise_rules.extend(_DEFAULT_NOISE_RULES)

        if console:
            self._sinks.append(self._console_sink)
        if file_path:
            self.set_file(file_path)

    # ------------------------------------------------------------------
    # 主入口（与各层 log_service 回调签名一致）
    # ------------------------------------------------------------------

    def __call__(self, event: dict) -> None:
        """接收各层日志事件并处理（可直接作为 log_service 注入）。"""
        self.log(event)

    def log(self, event: dict) -> None:
        """处理一条日志事件。"""
        with self._lock:
            if self._closed:
                return
        record = self._build_record(event)
        with self._lock:
            if record.level < self._level:
                return
            noise_rules = list(self._noise_rules)
            filters = list(self._filters)
        # 噪音抑制：命中噪音规则的低价值事件被静默丢弃
        for event_name, predicate in noise_rules:
            if record.event == event_name and (
                predicate is None or predicate(record.fields)
            ):
                return
        for fn in filters:
            if not fn(record):
                return
        with self._lock:
            self._record_count += 1
            self._stats[record.event] = self._stats.get(record.event, 0) + 1
            level_name = record.level_name
            self._level_stats[level_name] = self._level_stats.get(level_name, 0) + 1
            sinks = list(self._sinks)
            subscribers = list(self._subscribers.get(record.event, ()))
        text = record.format(self._formatter)
        for sink in sinks:
            sink(text)
        for cb in subscribers:
            cb(record)

    # ------------------------------------------------------------------
    # 事件规范化
    # ------------------------------------------------------------------

    def _build_record(self, event: dict) -> LogRecord:
        event_name = str(event.get("event", "log"))
        fields = {
            k: v for k, v in event.items() if k not in ("event", "level", "message")
        }
        message = str(event.get("message", ""))
        return LogRecord(
            timestamp=time.time(),
            level=_infer_level(event),
            event=event_name,
            fields=fields,
            message=message,
        )

    # ------------------------------------------------------------------
    # 便捷方法
    # ------------------------------------------------------------------

    def debug(self, event: str, **fields: Any) -> None:
        """发送 DEBUG 级别日志。"""
        self.log({"event": event, "level": DEBUG, **fields})

    def info(self, event: str, **fields: Any) -> None:
        """发送 INFO 级别日志。"""
        self.log({"event": event, "level": INFO, **fields})

    def warning(self, event: str, **fields: Any) -> None:
        """发送 WARNING 级别日志。"""
        self.log({"event": event, "level": WARNING, **fields})

    def error(self, event: str, **fields: Any) -> None:
        """发送 ERROR 级别日志。"""
        self.log({"event": event, "level": ERROR, **fields})

    # ------------------------------------------------------------------
    # 配置
    # ------------------------------------------------------------------

    @property
    def level(self) -> int:
        """当前日志级别。"""
        with self._lock:
            return self._level

    def set_level(self, level: int) -> None:
        """设置日志级别（低于该级别的事件被丢弃）。"""
        with self._lock:
            self._level = level

    def set_formatter(self, formatter: Callable[[LogRecord], str]) -> None:
        """设置文本格式化器。"""
        with self._lock:
            self._formatter = formatter

    def add_sink(self, sink: Callable[[str], None]) -> None:
        """添加自定义输出目标（接收格式化文本）。"""
        with self._lock:
            self._sinks.append(sink)

    def remove_sink(self, sink: Callable[[str], None]) -> None:
        """解除已注册的输出目标。"""
        with self._lock:
            if sink in self._sinks:
                self._sinks.remove(sink)

    def set_console(self, enabled: bool) -> None:
        """启用 / 停用控制台输出。"""
        with self._lock:
            self._console_enabled = bool(enabled)
            if enabled and self._console_sink not in self._sinks:
                self._sinks.append(self._console_sink)
            elif not enabled and self._console_sink in self._sinks:
                self._sinks.remove(self._console_sink)

    @property
    def console_enabled(self) -> bool:
        """控制台输出是否启用。"""
        with self._lock:
            return self._console_enabled

    @property
    def file_path(self) -> str | None:
        """文件输出路径（None 表示未启用）。"""
        with self._lock:
            return self._file_path

    def set_file(self, file_path: str | None) -> None:
        """设置 / 停用文件输出（UTF-8 追加写）。"""
        with self._lock:
            if file_path is None:
                self._file_path = None
                if self._file_sink in self._sinks:
                    self._sinks.remove(self._file_sink)
                return
            self._file_path = str(file_path)
            Path(self._file_path).parent.mkdir(parents=True, exist_ok=True)
            if self._file_sink not in self._sinks:
                self._sinks.append(self._file_sink)

    # ------------------------------------------------------------------
    # 过滤器与订阅
    # ------------------------------------------------------------------

    def add_filter(self, fn: Callable[[LogRecord], bool]) -> None:
        """添加过滤器：返回 False 的事件被丢弃。"""
        with self._lock:
            self._filters.append(fn)

    def add_noise_rule(
        self,
        event: str,
        predicate: Callable[[dict], bool] | None = None,
    ) -> None:
        """添加噪音规则：命中该规则的记录被静默（不输出、不计入统计）。

        - predicate 接收事件字段 dict，返回 True 表示命中噪音；
        - predicate 为 None 表示该事件名全部静默（如节流器空转 flush）。
        """
        with self._lock:
            self._noise_rules.append((event, predicate))

    def clear_noise_rules(self) -> None:
        """清空全部噪音规则（含默认规则）。"""
        with self._lock:
            self._noise_rules.clear()

    def subscribe(self, event: str, callback: Callable[[LogRecord], None]) -> None:
        """订阅指定事件类型：回调接收规范化记录。"""
        with self._lock:
            self._subscribers.setdefault(event, []).append(callback)

    # ------------------------------------------------------------------
    # 统计与清理
    # ------------------------------------------------------------------

    def stats(self) -> dict:
        """返回事件统计（总数 / 按事件 / 按级别）。"""
        with self._lock:
            return {
                "records": self._record_count,
                "by_event": dict(self._stats),
                "by_level": dict(self._level_stats),
            }

    def clear(self) -> None:
        """清空统计。"""
        with self._lock:
            self._stats.clear()
            self._level_stats.clear()
            self._record_count = 0

    @property
    def closed(self) -> bool:
        """是否已关闭。"""
        with self._lock:
            return self._closed

    def close(self) -> None:
        """关闭日志服务（关闭后丢弃后续事件）。"""
        with self._lock:
            self._closed = True

    # ------------------------------------------------------------------
    # 内置输出目标
    # ------------------------------------------------------------------

    def _console_sink(self, text: str) -> None:
        print(text)

    def _file_sink(self, text: str) -> None:
        try:
            with open(self._file_path, "a", encoding="utf-8") as f:
                f.write(text + "\n")
        except OSError:
            pass  # 写入失败静默（不阻塞业务）

    def __repr__(self) -> str:
        with self._lock:
            return (
                f"LoggingService(level={self._level}, records={self._record_count}, "
                f"console={self._console_enabled}, file={self._file_path!r}, "
                f"closed={self._closed})"
            )

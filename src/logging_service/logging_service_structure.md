# 日志服务 (LoggingService) 结构说明

## 1. 文件作用

| 文件 | 说明 |
| --- | --- |
| `logging_service_structure.md` | 本文件，日志服务设计说明 |
| `logging_service.py` | 日志服务实现（层外横切服务） |

日志服务是**层外横切服务**：接收核心区 / 服务层 / 业务层 / 交互层各管理器发送的日志事件，实现**一份日志看全局**。

---

## 2. 定位

```
核心区管理器 ──日志事件──┐
服务层管理器 ──日志事件──┤
业务层管理器 ──日志事件──┼──▶ 日志服务 (LoggingService)
交互层交互器 ──日志事件──┘
```

- 各层均以 `log_service` 回调（`Callable[[dict], None]`）注入日志服务；
- 日志服务的 `__call__` 签名与回调一致，**可直接作为 `log_service` 注入各层**。

---

## 3. 组件与接口

### 3.1 日志级别

| 级别 | 值 | 说明 |
| --- | --- | --- |
| DEBUG | 10 | 调试信息 |
| INFO | 20 | 常规信息（默认） |
| WARNING | 30 | 警告（`ok=False` 且无错误字段） |
| ERROR | 40 | 错误（含错误字段 / `ok=False`） |

级别推断规则：显式 `level` 字段 > `ok=False`（有错误字段为 ERROR，否则 WARNING）> 含错误字段（ERROR）> INFO。

### 3.2 事件规范化（LogRecord）

| 字段 | 说明 |
| --- | --- |
| `timestamp` | 时间戳（秒） |
| `level` | 日志级别 |
| `event` | 事件类型（如 `schedule` / `allow_send` / `service_start`） |
| `fields` | 附加字段（`ok` / `requester` / `task_id` / `path` 等） |
| `message` | 消息文本（可选） |

### 3.3 主要接口

| 接口 | 功能 |
| --- | --- |
| `__call__(event)` / `log(event)` | 接收各层日志事件并处理（注入回调入口） |
| `debug / info / warning / error` | 便捷发送指定级别日志 |
| `set_level` / `set_formatter` | 级别过滤 / 文本格式配置 |
| `add_sink` / `set_console` / `set_file` | 输出目标（自定义 / 控制台 / 文件） |
| `add_filter` | 事件过滤（返回 False 丢弃） |
| `subscribe(event, cb)` | 事件订阅（统计 / 联动） |
| `stats()` / `clear()` | 事件统计 / 清空 |
| `close()` | 关闭（丢弃后续事件） |

---

## 4. 输出

- **默认文本格式**：`[YYYY-MM-DD HH:MM:SS.mmm][级别][事件] 字段列表`
- **JSON 行格式**：`json_formatter(record)`，便于机器解析
- **控制台**：`print` 输出；**文件**：UTF-8 追加写

---

## 5. 注入方式（示例）

```python
from logging_service import LoggingService, INFO

log_svc = LoggingService(level=INFO, console=True, file_path="logs/app.log")

mm = MemoryManager(log_service=log_svc)              # 核心区
svc = ServiceManager(memory_manager=mm, log_service=log_svc)   # 服务层
biz = BusinessScheduler(service_manager=svc, log_service=log_svc)  # 业务层
# 交互层各组件同样注入 log_service=log_svc
```

> 一份日志服务注入四层，即可实现「一份日志看全局」。

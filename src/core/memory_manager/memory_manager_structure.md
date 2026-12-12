# 内存管理器 (MemoryManager) 结构解释

## 1. 文件作用

| 文件 | 说明 |
| --- | --- |
| `memory_manager_structure.pu` | 内存管理器结构图（PlantUML 源文件） |
| `memory_manager_structure.md` | 本文件，解释内存管理器的结构 |
| `memory_manager.py` | 内存管理器实现代码 |

---

## 2. 定位

内存管理器是**核心区 (Core) 的对外总入口**，负责：

- 接收服务管理器的调度信号（1. 调度信号）
- 返回「允许发送」授权（2. 允许发送）
- 持有并协调静态内存 / 动态内存 / 外部动态内存管理器
- 发送日志事件（横切关注点）

**主要调用者：**
- **服务管理器**：发送调度信号、接收允许发送授权
- **日志服务**：接收内存管理器的日志事件

---

## 3. 结构说明

```
内存管理器 MemoryManager
├── 已调度请求者 scheduled（调度记录）
├── 接收调度信号 receive_schedule
├── 允许发送 allow_send
├── 日志事件 log_event
└── 管理的子组件
    ├── 静态内存管理器 StaticMemoryManager
    ├── 动态内存管理器 DynamicMemoryManager
    └── 外部动态内存管理器 ExternalDynamicMemoryManager
```

---

## 4. 方法详解

> 符号约定：**形参** 列出参数名与类型；**输出** 为返回值；**谁调用** 说明调用方。

### 4.1 构造

#### `__init__(static_memory_manager=None, dynamic_memory_manager=None, external_dynamic_memory_manager=None, log_service=None)`
| 项目 | 说明 |
| --- | --- |
| 功能 | 创建内存管理器，可注入三个子管理器与日志服务 |
| 形参 | 各子管理器实例；`log_service: Callable[[dict], None]` |
| 谁调用 | 系统组装时创建 |

### 4.2 协作注入

#### `set_static_memory_manager(smgr)` / `set_dynamic_memory_manager(dmgr)` / `set_external_dynamic_memory_manager(emgr)`
| 项目 | 说明 |
| --- | --- |
| 功能 | 注入 / 替换管理的子管理器 |
| 谁调用 | 系统组装时注入依赖 |

#### `set_log_service(log_service)`
| 项目 | 说明 |
| --- | --- |
| 功能 | 设置日志服务（横切关注点） |
| 形参 | `log_service: Callable[[dict], None]` |
| 谁调用 | 系统组装时注入 |

---

### 4.3 调度信号（服务管理器 → 内存管理器）

#### `receive_schedule(requester)`
| 项目 | 说明 |
| --- | --- |
| 功能 | 接收服务管理器的调度信号（1. 调度信号），记录调度者并记日志 |
| 形参 | `requester: str` — 请求者标识（服务管理器） |
| 输出 | `bool` — 成功返回 `True` |
| 谁调用 | 服务管理器 |

### 4.4 允许发送（内存管理器 → 服务管理器）

#### `allow_send(requester)`
| 项目 | 说明 |
| --- | --- |
| 功能 | 允许发送（2. 允许发送）：仅已调度请求者获得授权 |
| 形参 | `requester: str` |
| 输出 | `bool` — 已调度返回 `True`，否则 `False` |
| 谁调用 | 服务管理器（申请发送授权） |

#### `revoke_schedule(requester)`
| 项目 | 说明 |
| --- | --- |
| 功能 | 撤销调度授权 |
| 形参 | `requester: str` |
| 输出 | 无 |
| 谁调用 | 管理器侧回收授权 |

---

### 4.5 访问子组件

| 属性 | 说明 | 谁调用 |
| --- | --- | --- |
| `static_memory` | 静态内存管理器 | 外部统一访问核心区组件 |
| `dynamic_memory` | 动态内存管理器 | 外部统一访问核心区组件 |
| `external` | 外部动态内存管理器 | 外部统一访问核心区组件 |

---

## 5. 信号流程

```
① 服务管理器 ──调度信号──▶ 内存管理器
② 内存管理器 ──允许发送──▶ 服务管理器
（横切）内存管理器 ──日志事件──▶ 日志服务
```

---

## 6. 使用示例

```python
from memory_manager import MemoryManager

# 组装（注入子管理器与日志服务）
events = []
mm = MemoryManager(log_service=lambda e: events.append(e))

# 1. 服务管理器发调度信号
mm.receive_schedule("service_manager")

# 2. 允许发送（仅已调度者可获授权）
mm.allow_send("service_manager")      # True
mm.allow_send("other")                # False

# 3. 撤销授权
mm.revoke_schedule("service_manager")
mm.allow_send("service_manager")      # False

# 4. 日志已记录
# events -> [{'event': 'schedule', ...}, {'event': 'allow_send', ...}, ...]
```

---

## 7. 与核心区架构图的对应关系

| 架构图关系 | 落点 |
| --- | --- |
| 服务管理器 → 内存管理器：1. 调度信号 | `receive_schedule` |
| 内存管理器 → 服务管理器：2. 允许发送 | `allow_send` |
| 内存管理器 → 日志服务：日志事件 | `_log_event`（注入日志服务） |

---

## 8. 线程安全

- 所有操作经内部 `RLock` 保护（可重入）。
- 多线程可安全调度与授权。

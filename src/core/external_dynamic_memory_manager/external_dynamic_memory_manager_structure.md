# 外部动态内存管理器 (ExternalDynamicMemoryManager) 结构解释

## 1. 文件作用

| 文件 | 说明 |
| --- | --- |
| `external_dynamic_memory_manager_structure.pu` | 外部动态内存管理器结构图（PlantUML 源文件） |
| `external_dynamic_memory_manager_structure.md` | 本文件，解释外部动态内存管理器的结构 |
| `external_dynamic_memory_manager.py` | 外部动态内存管理器实现代码 |

---

## 2. 定位

外部动态内存管理器是**核心区 (Core)** 内的组件（不属于服务层），负责与外部世界（服务管理器）交互，并**发起动态内存分配**。

**主要调用者：**
- **服务管理器**：发送任务信号、接收返回结果（含任务化分配：`stl_import` / `allocate` 信号均经 `receive_task` 下发）
- **动态内存管理器**：发起分配、接收分配完成信号

---

## 3. 结构说明

```
外部动态内存管理器 ExternalDynamicMemoryManager
├── 任务集合 tasks（任务状态管理）
├── 接收任务信号 receive_task
├── 发起分配 allocate
├── 分配完成回调 on_allocated
└── 返回结果 return_result
```

---

## 4. 方法详解

> 符号约定：**形参** 列出参数名与类型；**输出** 为返回值；**谁调用** 说明调用方。

### 4.1 构造

#### `__init__(dynamic_memory_manager=None)`
| 项目 | 说明 |
| --- | --- |
| 功能 | 创建外部动态内存管理器；若传入动态内存管理器则自动挂接分配完成回调 |
| 形参 | `dynamic_memory_manager: DynamicMemoryManager \| None` |
| 谁调用 | 系统组装时创建 |

### 4.2 协作注入

#### `set_dynamic_memory_manager(dyn_mgr)`
| 项目 | 说明 |
| --- | --- |
| 功能 | 设置动态内存管理器，并挂接分配完成回调（`NotifySignal`） |
| 形参 | `dyn_mgr: DynamicMemoryManager` |
| 谁调用 | 系统组装时注入依赖 |

#### `set_result_callback(callback)`
| 项目 | 说明 |
| --- | --- |
| 功能 | 设置返回结果回调（服务管理器） |
| 形参 | `callback: Callable[[Any], None]` |
| 谁调用 | 服务管理器注册结果接收 |

---

### 4.3 任务信号（服务管理器 → 外部动态内存管理器）

#### `receive_task(task_id, block_name="default")`
| 项目 | 说明 |
| --- | --- |
| 功能 | 接收服务管理器的任务信号：记录任务并发起动态内存分配 |
| 形参 | `task_id: str` — 任务标识；`block_name: str = "default"` — 目标内存块名 |
| 输出 | `bool` — 成功返回 `True`；动态内存管理器未注入返回 `False` |
| 谁调用 | 服务管理器（3. 任务信号） |

---

### 4.4 分配动态内存（外部动态内存管理器 → 动态内存）

#### `allocate(block_name)`
| 项目 | 说明 |
| --- | --- |
| 功能 | 发起动态内存分配 |
| 形参 | `block_name: str` |
| 输出 | `Any \| None` — 分配得到的动态内存块；未注入动态内存管理器返回 `None` |
| 谁调用 | 内部（`receive_task`，任务化分配路径） |

---

### 4.5 分配完成信号（动态内存 → 外部动态内存管理器）

#### `_on_allocated(block_id)`（回调）
| 项目 | 说明 |
| --- | --- |
| 功能 | 分配完成回调：将对应任务状态更新为 `allocated` |
| 形参 | `block_id: str` — 已完成分配的内存块名 |
| 谁调用 | 动态内存管理器的分配完成通知（`NotifySignal`） |

---

### 4.6 返回结果（外部动态内存管理器 → 服务管理器）

#### `return_result(result)`
| 项目 | 说明 |
| --- | --- |
| 功能 | 向服务管理器返回结果 |
| 形参 | `result: Any` — 要返回的结果 |
| 输出 | 无 |
| 谁调用 | 外部动态内存管理器（任务完成后） |

---

### 4.7 任务管理

#### `task_status(task_id)`
| 项目 | 说明 |
| --- | --- |
| 功能 | 查询任务状态（`allocating` / `allocated`） |
| 形参 | `task_id: str` |
| 输出 | `str \| None` — 状态；任务不存在返回 `None` |
| 谁调用 | 服务管理器 / 调试查询 |

#### `task_count()`
| 项目 | 说明 |
| --- | --- |
| 功能 | 当前任务数量 |
| 输出 | `int` |
| 谁调用 | 外部统计 |

---

## 5. 信号流程

```
① 服务管理器 ──任务信号──▶ 外部动态内存管理器
② 外部动态内存管理器 ──分配动态内存──▶ 动态内存管理器
③ 动态内存管理器（NotifySignal）──分配完成信号──▶ 外部动态内存管理器
④ 外部动态内存管理器 ──返回结果──▶ 服务管理器
```

---

## 6. 使用示例

```python
from external_dynamic_memory_manager import ExternalDynamicMemoryManager
from dynamic_memory.manager import DynamicMemoryManager

# 组装
dyn_mgr = DynamicMemoryManager()
ext_mgr = ExternalDynamicMemoryManager(dynamic_memory_manager=dyn_mgr)

# 注册返回结果回调
results = []
ext_mgr.set_result_callback(lambda r: results.append(r))

# 接收任务信号（自动分配）
ext_mgr.receive_task("task1", block_name="task1_block")
ext_mgr.task_status("task1")          # 'allocating' 或 'allocated'

# 返回结果
ext_mgr.return_result({"task": "task1", "ok": True})
# results -> [{"task": "task1", "ok": True}]
```

---

## 7. 与核心区架构图的对应关系

| 架构图关系 | 落点 |
| --- | --- |
| 服务管理器 → 外部动态内存管理器：3. 任务信号 | `receive_task` |
| 外部动态内存管理器 → 动态内存：4. 分配动态内存 | `allocate`（经动态内存管理器） |
| 动态内存 → 外部动态内存管理器：分配完成信号 | `_on_allocated`（NotifySignal 回调） |
| 外部动态内存管理器 → 服务管理器：5. 返回结果 | `return_result` |

---

## 8. 线程安全

- 所有操作经内部 `RLock` 保护（可重入）。

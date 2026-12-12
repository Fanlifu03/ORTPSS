# 历史管理器 (HistoryManager) 结构解释

## 1. 文件作用

| 文件 | 说明 |
| --- | --- |
| `history_manager_structure.pu` | 历史管理器结构图（PlantUML 源文件） |
| `history_manager_structure.md` | 本文件，解释历史管理器的结构 |
| `history_manager.py` | 历史管理器实现代码 |

---

## 2. 历史管理器定位

历史管理器是核心区「动态内存 (DynamicMemory)」下的组件，负责**记录动态内存块的修改情况**，支持历史读取与撤销 / 重做。

**主要调用者：**
- 服务层 `PoseHistoryStore`：提交位姿历史记录（调用 `HistoryManager.record` / `record_change`）
- **线程处理器**：经同意后读取历史数据（回滚 / 历史恢复）

---

## 3. 结构说明

```
历史管理器 HistoryManager
├── 修改日志 records（全部修改记录）
│   ├── 修改记录 1（块名 / 路径 / 旧值 / 新值 / 版本 / 序号）
│   ├── 修改记录 2
│   └── 修改记录 ...
├── 撤销栈 undo_stack（最近修改）
└── 重做栈 redo_stack（被撤销的修改）
```

### 修改记录 (ChangeRecord)

| 字段 | 说明 |
| --- | --- |
| `block_name` | 被修改的动态内存块名称 |
| `path` | 标签路径 |
| `old_value` | 修改前旧值 |
| `new_value` | 修改后新值 |
| `version` | 写入后的版本号 |
| `seq` | 记录序号（自增） |

---

## 4. 方法详解

> 符号约定：**形参** 列出参数名与类型；**输出** 为返回值；**谁调用** 说明调用方。

### 4.1 构造

#### `__init__(max_history=None)`
| 项目 | 说明 |
| --- | --- |
| 功能 | 创建历史管理器：修改日志、撤销栈、重做栈 |
| 形参 | `max_history: int \| None = None` — 修改日志可选上限（None 不限） |
| 谁调用 | 动态内存（创建历史管理器时） |

---

### 4.2 记录修改

#### `record_change(block_name, path, old_value=None, new_value=None, version=0)`
| 项目 | 说明 |
| --- | --- |
| 功能 | 构造并记录一次修改，返回该记录 |
| 形参 | `block_name: str`；`path: str`；`old_value: Any`；`new_value: Any`；`version: int` |
| 输出 | `ChangeRecord` — 新建的修改记录 |
| 谁调用 | PoseHistoryStore |

#### `record(change)`
| 项目 | 说明 |
| --- | --- |
| 功能 | 记录一条已构造的修改记录（自动分配序号） |
| 形参 | `change: ChangeRecord` |
| 输出 | 无 |
| 谁调用 | PoseHistoryStore |

---

### 4.3 历史读取

#### `records()`
| 项目 | 说明 |
| --- | --- |
| 功能 | 返回全部修改记录副本 |
| 输出 | `list[ChangeRecord]` |
| 谁调用 | 线程处理器（经同意读取历史）、业务模块 |

#### `last_record()`
| 项目 | 说明 |
| --- | --- |
| 功能 | 返回最近一条修改记录 |
| 输出 | `ChangeRecord \| None` |
| 谁调用 | 外部查看最新修改 |

#### `records_for_block(block_name)`
| 项目 | 说明 |
| --- | --- |
| 功能 | 返回指定内存块的修改记录 |
| 形参 | `block_name: str` |
| 输出 | `list[ChangeRecord]` |
| 谁调用 | 业务模块按块查询历史 |

#### `record_at(index)`
| 项目 | 说明 |
| --- | --- |
| 功能 | 按下标返回修改记录 |
| 形参 | `index: int` |
| 输出 | `ChangeRecord \| None`（越界返回 None） |
| 谁调用 | 外部定位历史 |

#### `__len__()`
| 项目 | 说明 |
| --- | --- |
| 功能 | 修改记录总数（`len(history)`） |
| 输出 | `int` |
| 谁调用 | 外部统计 |

---

### 4.4 撤销 / 重做

#### `can_undo()` / `can_redo()`
| 项目 | 说明 |
| --- | --- |
| 功能 | 是否可撤销 / 可重做 |
| 输出 | `bool` |
| 谁调用 | 业务层撤销 / 重做入口判断 |

#### `undo()`
| 项目 | 说明 |
| --- | --- |
| 功能 | 撤销：弹出最近修改记录（调用方据此**恢复旧值**） |
| 输出 | `ChangeRecord \| None` — 被撤销的记录；无可撤销时返回 None |
| 谁调用 | 业务层撤销操作 |

#### `redo()`
| 项目 | 说明 |
| --- | --- |
| 功能 | 重做：重新应用被撤销的修改（调用方据此**应用新值**） |
| 输出 | `ChangeRecord \| None` |
| 谁调用 | 业务层重做操作 |

> **新修改会使重做栈失效**：一旦 `record` 新修改，`redo_stack` 清空。

#### `clear()`
| 项目 | 说明 |
| --- | --- |
| 功能 | 清空全部历史（修改日志 / 撤销栈 / 重做栈） |
| 输出 | 无 |
| 谁调用 | 重置历史时 |

---

## 5. 使用示例

```python
from history_manager import HistoryManager, ChangeRecord

history = HistoryManager()

# 1. 记录修改
history.record_change("task1", "task.state", "idle", "running", version=1)
history.record_change("task1", "task.state", "running", "done", version=2)

# 2. 历史读取
len(history)                          # 2
history.last_record()                 # 记录2（running -> done）
history.records_for_block("task1")    # [记录1, 记录2]

# 3. 撤销 / 重做
rec = history.undo()                  # 弹出记录2（恢复 old_value="running"）
rec = history.undo()                  # 弹出记录1（恢复 old_value="idle"）
history.can_undo()                    # False
history.can_redo()                    # True
rec = history.redo()                  # 重新应用记录1（new_value="running"）
```

---

## 6. 与核心区架构图的对应关系

| 架构图关系 | 落点 |
| --- | --- |
| PoseHistoryStore → HistoryManager | `record` / `record_change`（PoseHistoryStore 调用） |
| 线程处理器 → 历史管理器：读取数据（经同意） | `records` / `records_for_block` 等读取方法 |
| 撤销 / 重做 | `undo` / `redo` / `can_undo` / `can_redo` |

---

## 7. 线程安全

- 所有操作经内部 `RLock` 保护（可重入）。
- 多线程可安全记录与读取历史。

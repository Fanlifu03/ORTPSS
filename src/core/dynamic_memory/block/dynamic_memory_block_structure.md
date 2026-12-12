# 动态内存块 (DynamicMemoryBlock) 数据存储结构解释

## 1. 文件作用

| 文件 | 说明 |
| --- | --- |
| `dynamic_memory_block_structure.pu` | 动态内存块数据存储结构图（PlantUML 源文件） |
| `dynamic_memory_block_structure.md` | 本文件，解释动态内存块的数据存储结构 |
| `dynamic_memory_block.py` | 动态内存块实现代码 |

---

## 2. 动态内存块定位

动态内存块是核心区「动态内存 (DynamicMemory)」下的**数据存储单元**，用于存储**任务数据**，可被：

- **动态内存管理器**读写（读取数据 / 写入数据）
- **线程处理器**经许可后读写（外部接口）

---

## 3. 数据存储结构（树状标签结构）

与静态内存块一致，采用**树状标签结构**：

```
最大标签（统领）
├── 标签 A → 值
│   └── 子标签 A1 → 值
└── 标签 B → 值
```

**结构规则：**

| # | 规则 | 说明 |
| --- | --- | --- |
| 1 | 一个最大标签统领 | 整个存储区由「最大标签」统领全局 |
| 2 | 每个标签下可放多个子标签 | 一个标签可包含多个子标签 |
| 3 | 标签下还可放标签 | 子标签可继续嵌套，逐级细分 |
| 4 | 最末存放值 | 标签层层细分，直到存放具体值 |

---

## 4. 标签路径

通过**标签路径**访问数据，路径用 `.` 分隔：

```
task.state.pose
   └────┬────┘
    标签路径（3 层）
```

---

## 5. 版本号机制（核心特性）

- 每次**写入**（`set` / `delete` / `clear`）都会使版本号**自增**
- **读取**不影响版本号
- 版本号作为**回滚 / 历史追踪**的依据（配合历史管理器）

```
版本号 0 → set → 版本号 1 → delete → 版本号 2 → ...
```

---

## 6. 方法详解

> 符号约定：**形参** 列出参数名与类型；**输出** 为返回值；**异常** 为可能抛出的错误；**谁调用** 说明调用方。

### 6.1 构造

#### `__init__(name="default")`
| 项目 | 说明 |
| --- | --- |
| 功能 | 创建动态内存块：名称、读写锁、空标签树、版本号 0、open 状态 |
| 形参 | `name: str = "default"` — 内存块名称 |
| 输出 | 无（构造器） |
| 谁调用 | 分配器（`allocate`）创建块时 |

#### 属性 `name` / `version` / `closed`
| 项目 | 说明 |
| --- | --- |
| 功能 | 分别返回名称 / 当前版本号 / 是否已关闭 |
| 输出 | `str` / `int` / `bool` |
| 谁调用 | 动态内存管理器、历史管理器（追踪版本） |

---

### 6.2 数据读写（写入自增版本号）

#### `set(path, value)`
| 项目 | 说明 |
| --- | --- |
| 功能 | 按标签路径写入数据（版本号自增） |
| 形参 | `path: str \| Sequence[str]`；`value: Any` |
| 输出 | 无 |
| 异常 | `TypeError`（非法路径）；`RuntimeError`（块已关闭） |
| 谁调用 | 动态内存管理器（写入）、线程处理器（经许可） |

#### `get(path, default=None)`
| 项目 | 说明 |
| --- | --- |
| 功能 | 按标签路径读取数据 |
| 形参 | `path: str \| Sequence[str]`；`default: Any = None` |
| 输出 | `Any` — 读取的值；无值时返回 `default` |
| 异常 | `TypeError`；`RuntimeError`（块已关闭） |
| 谁调用 | 动态内存管理器（读取）、线程处理器（经许可） |

#### `delete(path)`
| 项目 | 说明 |
| --- | --- |
| 功能 | 删除标签（含子树），版本号自增 |
| 形参 | `path: str \| Sequence[str]` |
| 输出 | `bool` — 删除成功返回 `True`；路径不存在返回 `False` |
| 谁调用 | 动态内存管理器 / 业务模块清理数据 |

#### `contains(path)`
| 项目 | 说明 |
| --- | --- |
| 功能 | 判断标签路径是否存在 |
| 形参 | `path: str \| Sequence[str]` |
| 输出 | `bool` |
| 谁调用 | 业务模块查询 |

---

### 6.3 查询与清理

#### `keys(path="")` / `top_tags()`
| 项目 | 说明 |
| --- | --- |
| 功能 | 列出子标签 / 顶层标签（首个即最大标签） |
| 输出 | `list[str]` |
| 谁调用 | 业务模块遍历标签 |

#### `clear()`
| 项目 | 说明 |
| --- | --- |
| 功能 | 清空全部数据（版本号自增） |
| 输出 | 无 |
| 谁调用 | 动态内存管理器 / 业务模块重置 |

#### `close()`
| 项目 | 说明 |
| --- | --- |
| 功能 | 关闭内存块，关闭后不可再读写 |
| 输出 | 无 |
| 谁调用 | 释放器（`deallocate` 销毁块时） |

---

### 6.4 运算符与调试

| 方法 | 说明 | 谁调用 |
| --- | --- | --- |
| `__len__()` | 统计标签节点数量 | 外部统计 |
| `__contains__(path)` | 支持 `path in block` | 业务模块 |
| `__repr__()` | 字符串描述（含版本号 / 关闭状态） | 调试 / 日志 |

---

## 7. 使用示例

```python
from dynamic_memory_block import DynamicMemoryBlock

block = DynamicMemoryBlock("task1")

# 写入（版本号自增）
block.set("task.state", "running")
block.set("task.state.pose", [1, 2, 3])
print(block.version)                    # 2

# 读取
block.get("task.state.pose")            # [1, 2, 3]

# 删除（版本号自增）
block.delete("task.state.pose")         # True
print(block.version)                    # 3

# 关闭
block.close()
block.set("task.state", "x")            # RuntimeError: block is closed
```

---

## 8. 线程安全

- 所有操作经内部 `RLock` 保护（可重入）。
- 多线程可安全并发读写；关闭后所有操作抛 `RuntimeError`。

---

## 9. 与代码的对应关系

| 结构图元素 | 代码实现 |
| --- | --- |
| 动态内存块 DynamicMemoryBlock | `class DynamicMemoryBlock` |
| 名称 name | `self._name` |
| 读写锁 lock | `self._lock = threading.RLock()` |
| 版本号 version | `self._version`（写入自增） |
| 状态 status | `self._closed`（close 置位） |
| 数据存储区 data（树状标签） | `_TagNode` 节点树（`_root` 根节点） |

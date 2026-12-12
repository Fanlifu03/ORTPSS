# 静态内存块 (StaticMemoryBlock) 数据存储结构解释

## 1. 文件作用

| 文件 | 说明 |
| --- | --- |
| `static_memory_block_structure.pu` | 静态内存块数据存储结构图（PlantUML 源文件） |
| `static_memory_block_structure.md` | 本文件，解释静态内存块的数据存储结构 |
| `static_memory_block.py` | 静态内存块实现代码 |

---

## 2. 静态内存块定位

静态内存块是核心区「静态内存 (StaticMemory)」下的**数据存储单元**（静态内存由静态内存管理器 + 静态内存块组成），用于存储系统级全局共享数据，如：

- 机器人模型
- 系统配置
- 仿真状态

**主要调用者**：静态内存管理器（管理 / 读写）、动态内存管理器（经同意读写）。

---

## 3. 数据存储结构（树状层级）

静态内存块采用**树状层级结构**存储数据：

```
最大标签（统领）
├── 标签 A
│   ├── 子标签 A1 → 值
│   └── 子标签 A2
│       └── 子标签 A2-1 → 值
└── 标签 B
    └── 子标签 B1 → 值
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

通过**标签路径**访问数据，路径用 `.` 分隔各层标签：

```
robot_system.robot_model.joint
   └────────┬─────────┘
        标签路径（3 层）
```

**示例（机器人系统）：**

```
最大标签 = robot_system
├── robot_model            → 机器人模型数据
│   ├── joint              → 关节数据
│   └── link               → 连杆数据
└── sim_state              → 仿真状态
    └── pose               → 位姿数据
```

---

## 5. 方法详解

> 符号约定：**形参** 列出参数名与类型；**输出** 为返回值；**异常** 为可能抛出的错误；**谁调用** 说明调用方。

### 5.1 构造

#### `__init__(name="default")`
| 项目 | 说明 |
| --- | --- |
| 功能 | 创建静态内存块：初始化名称、读写锁、空的标签树（虚拟根节点） |
| 形参 | `name: str = "default"` — 内存块名称 |
| 输出 | 无（构造器） |
| 谁调用 | 静态内存管理器创建块时（`create_block` / 默认块） |

#### `name`（属性）
| 项目 | 说明 |
| --- | --- |
| 功能 | 返回内存块名称（只读） |
| 形参 | 无 |
| 输出 | `str` — 内存块名称 |
| 谁调用 | 管理器 / 外部标识内存块 |

---

### 5.2 数据读写

#### `set(path, value)`
| 项目 | 说明 |
| --- | --- |
| 功能 | 按标签路径存数据；路径上的标签不存在时自动创建 |
| 形参 | `path: str \| Sequence[str]` — 标签路径（如 `"a.b.c"` 或 `["a","b","c"]`）；`value: Any` — 要写入的值 |
| 输出 | 无 |
| 异常 | `TypeError` — 路径类型不受支持 |
| 谁调用 | 静态内存管理器（经同意写入）、动态内存管理器、业务模块 |

#### `get(path, default=None)`
| 项目 | 说明 |
| --- | --- |
| 功能 | 按标签路径取数据 |
| 形参 | `path: str \| Sequence[str]` — 标签路径；`default: Any = None` — 路径不存在或未设置值时返回 |
| 输出 | `Any` — 读取的值；无值时返回 `default` |
| 异常 | `TypeError` — 路径类型不受支持 |
| 谁调用 | 静态内存管理器（经同意读取）、动态内存管理器、业务模块 |

#### `delete(path)`
| 项目 | 说明 |
| --- | --- |
| 功能 | 删除标签路径（连同其整棵子树） |
| 形参 | `path: str \| Sequence[str]` — 标签路径 |
| 输出 | `bool` — 删除成功返回 `True`；路径不存在返回 `False` |
| 谁调用 | 管理器 / 业务模块清理数据 |

#### `contains(path)`
| 项目 | 说明 |
| --- | --- |
| 功能 | 判断标签路径是否存在 |
| 形参 | `path: str \| Sequence[str]` — 标签路径 |
| 输出 | `bool` — 存在返回 `True` |
| 谁调用 | 业务模块查询数据是否存在 |

---

### 5.3 查询

#### `keys(path="")`
| 项目 | 说明 |
| --- | --- |
| 功能 | 返回指定路径下的子标签名列表 |
| 形参 | `path: str \| Sequence[str] = ""` — 标签路径，空表示根 |
| 输出 | `list[str]` — 子标签名列表；路径不存在返回 `[]` |
| 谁调用 | 业务模块遍历子标签 |

#### `top_tags()`
| 项目 | 说明 |
| --- | --- |
| 功能 | 返回顶层标签列表（首个即「最大标签」） |
| 形参 | 无 |
| 输出 | `list[str]` — 顶层标签名列表 |
| 谁调用 | 业务模块查看统领标签 |

#### `clear()`
| 项目 | 说明 |
| --- | --- |
| 功能 | 清空全部数据（保留块本身） |
| 形参 | 无 |
| 输出 | 无 |
| 谁调用 | 管理器 / 业务模块重置数据 |

---

### 5.4 运算符与调试

#### `__len__()`
| 项目 | 说明 |
| --- | --- |
| 功能 | 统计全部标签节点数量（供 `len(block)` 使用） |
| 形参 | 无 |
| 输出 | `int` — 标签节点总数 |
| 谁调用 | 外部统计 / 调试 |

#### `__contains__(path)`（支持 `in` 运算符）
| 项目 | 说明 |
| --- | --- |
| 功能 | 支持 `path in block` 语法（等同 `contains`） |
| 形参 | `path: str \| Sequence[str]` — 标签路径 |
| 输出 | `bool` — 存在返回 `True` |
| 谁调用 | 业务模块简洁判断 |

#### `__repr__()`
| 项目 | 说明 |
| --- | --- |
| 功能 | 返回内存块的字符串描述 |
| 形参 | 无 |
| 输出 | `str` — 如 `StaticMemoryBlock(name='default', nodes=5)` |
| 谁调用 | 调试 / 日志输出 |

---

### 5.5 内部实现（不对外）

| 方法 | 说明 |
| --- | --- |
| `_resolve(path)` | 沿路径解析节点；任一层缺失返回 `None`（内部） |
| `_ensure(path)` | 沿路径创建（或复用）节点，返回末端节点（内部） |
| `_split_path(path)` | 将路径拆分为标签列表（模块级函数，内部） |

---

## 6. 使用示例

```python
from static_memory_block import StaticMemoryBlock

block = StaticMemoryBlock("default")

# 最大标签统领
block.set("robot_system", None)

# 写入嵌套数据
block.set("robot_system.robot_model", model)       # 标签
block.set("robot_system.robot_model.joint", j)     # 子标签（嵌套）

# 按路径读取
data = block.get("robot_system.robot_model.joint")

# 检查 / 列表 / 删除
block.contains("robot_system.robot_model")         # True
block.keys("robot_system")                         # ['robot_model', ...]
block.top_tags()                                   # ['robot_system']
block.delete("robot_system.robot_model.joint")     # True

# 运算符
"robot_system" in block                            # True
len(block)                                         # 标签节点总数
```

---

## 7. 线程安全

- 所有读写操作经内部 `RLock` 保护（可重入）。
- **多读单写**：多个线程可安全并发读写同一静态内存块。

---

## 8. 与代码的对应关系

| 结构图元素 | 代码实现 |
| --- | --- |
| 静态内存块 StaticMemoryBlock | `class StaticMemoryBlock` |
| 名称 name | `self._name` |
| 读写锁 lock | `self._lock = threading.RLock()` |
| 数据存储区 data（树状结构） | `_TagNode` 节点树（`_root` 根节点） |
| 标签节点（name / 值 / 子标签） | `_TagNode`（`name` / `value` / `children`） |
| 标签路径操作 | `set` / `get` / `delete` / `contains` / `keys` / `top_tags` / `clear` |


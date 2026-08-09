# 静态内存管理器 (StaticMemoryManager) 结构解释

## 1. 文件作用

| 文件 | 说明 |
| --- | --- |
| `static_memory_manager_structure.pu` | 静态内存管理器结构图（PlantUML 源文件） |
| `static_memory_manager_structure.md` | 本文件，解释静态内存管理器的结构 |
| `static_memory_manager.py` | 静态内存管理器实现代码 |

---

## 2. 静态内存管理器定位

静态内存管理器是核心区「静态内存 (StaticMemory)」下的**管理组件**，负责：

- 管理多个静态内存块（创建 / 注册 / 获取 / 移除）
- 为动态内存管理器等访问者提供「申请同意 / 同意」机制
- 经同意后读写静态内存块中的共享数据

**主要调用者**：动态内存管理器（访问者）、内存管理器（注册 / 管理内存块）。

---

## 3. 结构说明

```
静态内存管理器 StaticMemoryManager
├── 读写锁 lock（线程安全保护）
├── 内存块集合 blocks（管理多个静态内存块）
│   ├── 静态内存块（默认）default
│   └── 静态内存块 ...（其他块）
├── 已授权访问者 granted（访问同意）
│   ├── 访问者 1（如动态内存管理器）
│   └── 访问者 2
└── 数据访问（经同意）
    ├── 读取数据 read_data
    └── 写入数据 write_data
```

---

## 4. 方法详解

> 符号约定：**形参** 列出参数名与类型；**输出** 为返回值；**异常** 为可能抛出的错误；**谁调用** 说明调用方。

### 4.1 构造

#### `__init__()`
| 项目 | 说明 |
| --- | --- |
| 功能 | 初始化管理器：创建读写锁、默认静态内存块（`default`）、空的已授权访问者集合 |
| 形参 | 无 |
| 输出 | 无（构造器） |
| 谁调用 | 系统启动时由内存管理器创建 |

---

### 4.2 内存块管理

#### `create_block(name)`
| 项目 | 说明 |
| --- | --- |
| 功能 | 创建并注册一个新的静态内存块 |
| 形参 | `name: str` — 内存块名称 |
| 输出 | `StaticMemoryBlock` — 新建的内存块 |
| 异常 | 无（同名块会被覆盖） |
| 谁调用 | 内存管理器 / 业务模块按需创建专用内存块 |

#### `register_block(name, block)`
| 项目 | 说明 |
| --- | --- |
| 功能 | 注册一个外部预先创建好的静态内存块 |
| 形参 | `name: str` — 块名称；`block: StaticMemoryBlock` — 外部创建的块对象 |
| 输出 | 无 |
| 谁调用 | 内存管理器注册预建块 |

#### `get_block(name="default")`
| 项目 | 说明 |
| --- | --- |
| 功能 | 按名称获取静态内存块 |
| 形参 | `name: str = "default"` — 块名称，默认取默认块 |
| 输出 | `StaticMemoryBlock \| None` — 存在的块；不存在返回 `None` |
| 谁调用 | 内部（`read_data` / `write_data`）、外部读取块时 |

#### `remove_block(name)`
| 项目 | 说明 |
| --- | --- |
| 功能 | 移除指定静态内存块 |
| 形参 | `name: str` — 块名称 |
| 输出 | `bool` — 移除成功返回 `True`；不存在或为 `default` 块返回 `False` |
| 谁调用 | 内存管理器 / 业务模块清理内存块 |

#### `block_names()`
| 项目 | 说明 |
| --- | --- |
| 功能 | 列出全部内存块名称 |
| 形参 | 无 |
| 输出 | `list[str]` — 内存块名称列表 |
| 谁调用 | 内存管理器查看已注册块 |

---

### 4.3 访问同意

#### `request_access(requester)`
| 项目 | 说明 |
| --- | --- |
| 功能 | 访问者申请同意访问静态内存 |
| 形参 | `requester: str` — 访问者标识（如 `"dynamic_memory_manager"`） |
| 输出 | `bool` — 当前实现始终返回 `True`（直接授予） |
| 谁调用 | 动态内存管理器（访问者）在访问前申请 |

#### `grant_access(requester)`
| 项目 | 说明 |
| --- | --- |
| 功能 | 授予访问同意（内部等同 `request_access`） |
| 形参 | `requester: str` — 访问者标识 |
| 输出 | `bool` — 授予成功返回 `True` |
| 谁调用 | 管理器侧主动授予访问权 |

#### `revoke_access(requester)`
| 项目 | 说明 |
| --- | --- |
| 功能 | 撤销访问者的访问同意 |
| 形参 | `requester: str` — 访问者标识 |
| 输出 | 无 |
| 谁调用 | 管理器侧回收访问权 |

#### `has_access(requester)`
| 项目 | 说明 |
| --- | --- |
| 功能 | 判断访问者是否已获得同意 |
| 形参 | `requester: str` — 访问者标识 |
| 输出 | `bool` — 已获同意返回 `True` |
| 谁调用 | 内部（`read_data` / `write_data` 权限检查）、外部查询 |

---

### 4.4 数据访问（经同意）

#### `read_data(requester, key, default=None, block_name="default")`
| 项目 | 说明 |
| --- | --- |
| 功能 | 经同意后从指定静态内存块读取数据 |
| 形参 | `requester: str` — 访问者标识；`key: str` — 标签路径；`default: Any = None` — 缺省值；`block_name: str = "default"` — 目标块 |
| 输出 | `Any` — 读取的值；路径不存在或未设置时返回 `default` |
| 异常 | `PermissionError` — 访问者未获同意；`KeyError` — 内存块不存在 |
| 谁调用 | 动态内存管理器（经同意后读取共享数据） |

#### `write_data(requester, key, value, block_name="default")`
| 项目 | 说明 |
| --- | --- |
| 功能 | 经同意后向指定静态内存块写入数据 |
| 形参 | `requester: str` — 访问者标识；`key: str` — 标签路径；`value: Any` — 要写入的值；`block_name: str = "default"` — 目标块 |
| 输出 | 无 |
| 异常 | `PermissionError` — 访问者未获同意；`KeyError` — 内存块不存在 |
| 谁调用 | 动态内存管理器（经同意后写入共享数据） |

#### `__repr__()`
| 项目 | 说明 |
| --- | --- |
| 功能 | 返回管理器的字符串描述 |
| 形参 | 无 |
| 输出 | `str` — 如 `StaticMemoryManager(blocks=1, granted=1)` |
| 谁调用 | 调试 / 日志输出 |

---

## 5. 访问同意流程

1. 访问者（如动态内存管理器）调用 `request_access("dynamic_memory_manager")` **申请同意**
2. 管理器 `grant_access` 同意后记入 `granted` 集合
3. 访问者凭同意调用 `read_data` / `write_data` 读写静态内存块

> 当前实现为直接授予；后续可扩展为令牌 / 许可机制。

---

## 6. 使用示例

```python
from static_memory_manager import StaticMemoryManager

mgr = StaticMemoryManager()

# 1. 访问者申请同意
mgr.request_access("dynamic_memory_manager")

# 2. 经同意后写入 / 读取
mgr.write_data("dynamic_memory_manager", "robot_model", model)   # 写入
mgr.read_data("dynamic_memory_manager", "robot_model")           # 读取

# 3. 创建专用内存块并操作
block = mgr.create_block("model")
block.set("robot_system.robot_model", model)

# 4. 管理
mgr.block_names()              # ['default', 'model']
mgr.remove_block("model")      # True
```

---

## 7. 与代码的对应关系

| 结构图元素 | 代码实现 |
| --- | --- |
| 静态内存管理器 StaticMemoryManager | `class StaticMemoryManager` |
| 读写锁 lock | `self._lock = threading.RLock()` |
| 内存块集合 blocks | `self._blocks: dict[str, StaticMemoryBlock]` |
| 已授权访问者 granted | `self._granted: set[str]` |
| 读取数据 read_data | `read_data()` 方法 |
| 写入数据 write_data | `write_data()` 方法 |
| 管理 / 读写静态内存块 | `create_block` / `get_block` / `read_data` / `write_data` 等 |
| 申请同意 / 同意 | `request_access` / `grant_access` |


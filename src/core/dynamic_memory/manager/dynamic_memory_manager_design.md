# 动态内存管理器 (DynamicMemoryManager) 详细设计

## 1. 文件作用

| 文件 | 说明 |
| --- | --- |
| `dynamic_memory_manager_design.pu` | 动态内存管理器详细设计图（PlantUML 源文件） |
| `dynamic_memory_manager_design.md` | 本文件，详细解释动态内存管理器的职责与协作 |
| `dynamic_memory_manager.py` | 动态内存管理器实现代码（后续实现） |

---

## 2. 定位

动态内存管理器是核心区「动态内存 (DynamicMemory)」下的**核心管理组件**。由于它工作复杂，细分为多个子组件，负责：

- 动态内存块的**生命周期管理**（分配 / 释放）
- 线程处理器的**并发许可控制**（申请同意 / 同意）
- 静态内存块的**经同意访问**（读写）
- 位姿撤销历史由服务层位姿领域模块维护；动态内存管理器不记录通用变更历史
- 分配完成的**通知**（外部动态内存管理器）

---

## 3. 子组件设计

```
动态内存管理器 DynamicMemoryManager
├── 块生命周期管理
│   ├── 分配器 Allocator
│   └── 释放器 Deallocator
├── 并发许可控制
│   └── 许可管理器 PermitManager
├── 静态内存访问
│   └── 静态内存访问 StaticAccess
└── 分配完成通知
    └── 分配完成通知 NotifySignal
```

### 3.1 块生命周期管理

| 子组件 | 职责 |
| --- | --- |
| 分配器 (Allocator) | 响应外部动态内存管理器的分配请求，创建动态内存块 |
| 释放器 (Deallocator) | 销毁不再使用的动态内存块，回收资源 |

### 3.2 并发许可控制

| 子组件 | 职责 |
| --- | --- |
| 许可管理器 (PermitManager) | 为线程处理器提供「申请同意 / 同意」机制；持许可者才可读写动态内存块 |

### 3.3 静态内存访问

| 子组件 | 职责 |
| --- | --- |
| 静态内存访问 (StaticAccess) | 经静态内存管理器同意后，读写静态内存块中的共享数据 |

### 3.4 历史职责

动态内存管理器不装配通用变更记录器。当前只有模型位姿变换具备撤销/重做，
由 `ModelTransformModule` 通过 `PoseHistoryStore` 维护；普通内存写入和重新导入
会改变块版本并使该位姿历史失效。`change_recorder/` 中的类与设计稿是未接入的
旧接口，不属于当前管理器职责。

### 3.5 分配完成通知

| 子组件 | 职责 |
| --- | --- |
| 分配完成通知 (NotifySignal) | 动态内存分配完成后，向外部动态内存管理器发送分配完成信号 |

---

## 4. 协作关系

| 信号 | 方向 | 说明 |
| --- | --- | --- |
| 分配动态内存 | 外部动态内存管理器 → 分配器 | 发起分配请求 |
| 创建块 | 分配器 → 动态内存块 | 分配内存 |
| 销毁块 | 释放器 → 动态内存块 | 回收内存 |
| 申请同意 | 线程处理器 → 许可管理器 | 请求读写许可 |
| 同意 / 许可 | 许可管理器 → 线程处理器 | 授予许可 |
| 申请同意 | 静态内存访问 → 静态内存管理器 | 请求访问静态内存 |
| 同意 | 静态内存管理器 → 静态内存访问 | 授予访问 |
| 读写（经同意） | 静态内存访问 → 静态内存块 | 读写共享数据 |
| 位姿撤销历史 | 位姿服务模块 → PoseHistoryStore | 仅记录模型位姿步骤 |
| 分配完成信号 | 分配完成通知 → 外部动态内存管理器 | 通知分配完成 |

---

## 5. 关键机制

| 机制 | 子组件 | 说明 |
| --- | --- | --- |
| 许可机制 | 许可管理器 | 线程处理器无许可禁止读写动态内存块，杜绝并发竞态 |
| 静态访问同意 | 静态内存访问 | 读写静态内存块必须先经静态内存管理器同意 |
| 位姿历史 | PoseHistoryStore | 仅位姿变换支持撤销 / 重做 |
| 生命周期管理 | 分配器 / 释放器 | 动态内存块按需创建与销毁 |

---

## 6. 与核心区架构图的对应关系

| 架构图关系 | 设计落点 |
| --- | --- |
| 外部动态内存管理器 → 动态内存：分配动态内存 | 分配器（创建块） |
| 线程处理器 → 动态内存管理器：申请同意 / 同意 | 许可管理器 |
| 动态内存管理器 → 静态内存管理器：申请同意 / 同意 | 静态内存访问 |
| 动态内存管理器 → 静态内存块：读取 / 写入（经同意） | 静态内存访问 |
| 动态内存管理器 → 动态内存块：读取 / 写入 | 管理器对外读写接口 |
| 位姿变换 → 位姿历史 | 服务层 PoseHistoryStore |
| 动态内存 → 外部动态内存管理器：分配完成信号 | 分配完成通知 |

---

## 7. 后续实现计划

```
src/core/dynamic_memory/
├── __init__.py
└── manager/                              # 动态内存管理器
    ├── dynamic_memory_manager_design.pu  # 详细设计图（本文件）
    ├── dynamic_memory_manager_design.md  # 详细设计解释（本文件）
    ├── dynamic_memory_manager.py         # 管理器实现（后续）
    ├── allocator/                        # 分配器 Allocator
    │   ├── allocator_design.pu
    │   ├── allocator_design.md
    │   └── allocator.py
    ├── deallocator/                      # 释放器 Deallocator
    │   ├── deallocator_design.pu
    │   ├── deallocator_design.md
    │   └── deallocator.py
    ├── permit_manager/                   # 许可管理器 PermitManager
    │   ├── permit_manager_design.pu
    │   ├── permit_manager_design.md
    │   └── permit_manager.py
    ├── static_access/                    # 静态内存访问 StaticAccess
    │   ├── static_access_design.pu
    │   ├── static_access_design.md
    │   └── static_access.py
    ├── change_recorder/                  # 变更记录器 ChangeRecorder
    │   ├── change_recorder_design.pu
    │   ├── change_recorder_design.md
    │   └── change_recorder.py
    └── notify_signal/                    # 分配完成通知 NotifySignal
        ├── notify_signal_design.pu
        ├── notify_signal_design.md
        └── notify_signal.py
```

> 说明：动态内存块（block/）与历史管理器（history/）将在后续按同样模式设计与实现。

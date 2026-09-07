# ORTPSS 服务层 (Service) 架构解释

## 1. 文件作用

| 文件 | 说明 |
| --- | --- |
| `service_architecture.pu` | 服务层细化架构图（PlantUML 源文件），描述服务层组件结构与信号关系 |
| `service_architecture.md` | 本文件，解释服务层架构的设计意图、组件职责与边界契约 |

服务层是四层架构中的第三层，位于业务层与核心区之间，**负责服务的统一调度与执行**。服务层代码统一位于 `src/service/` 目录下。

---

## 2. 服务层在总体架构中的定位

```
业务层 (Business) --> 服务层 (Service) --> 核心区 (Core)
                          |
                          v
              服务调度 + 内存访问 + 执行 + 线程处理
```

- **上游**：接收业务层（服务调度器）的信号 / 取消信号。
- **下游**：经线程处理器访问核心区内存（动态内存块读写需许可）。
- **职责**：统一调度内存访问与执行任务，隔离业务层与核心区。

---

## 3. 组件结构

```
服务层 (Service)
├── 服务管理器 (ServiceManager)
├── 内存访问模块 (MemoryAccessModule)
│   ├── 内存读取模块 (MemoryReadModule)
│   ├── 内存写入模块 (MemoryWriteModule)
│   ├── 资源管理器 (ResourceManager)（resource_manager/ 文件夹）
│   │   ├── 门面 (ResourceManager)
│   │   ├── 监控器 (Monitor)
│   │   └── 资源监控面板 (ResourceMonitorPanel)（自包含 UI）
│   └── 显示模块 (DisplayModule)
├── 执行模块 (ExecutionModule)
│   ├── 计算模块 (ComputationModule)
│   │   ├── 一次性计算 (OneShotCompute)（one_shot_compute/）
│   │   │   ├── 一次性计算 (ComputationModule)
│   │   │   └── STL 导入模块 (StlImportModule)
│   │   └── 周期仿真步进 (SimulationStep)
│   │       └── 仿真定时器 (SimulationTimer)
│   └── 网络/硬件通信模块 (Network/HardwareComm)
└── 线程处理器 (ThreadProcessor)
```

### 3.1 服务管理器 (ServiceManager)

服务层对外唯一总入口。接收业务层（服务调度器）的信号 / 取消信号，调度内存访问模块与执行模块，并直接管理线程处理器。

### 3.2 内存访问模块 (MemoryAccessModule)

| 组件 | 职责 |
| --- | --- |
| 内存读取模块 | 经线程处理器异步读取内存数据 |
| 内存写入模块 | 经线程处理器异步写入内存数据；块分配 / 释放均不经本模块（分配由服务管理器经外部动态内存管理器任务化下发，释放由核心层 deallocate 提供） |
| 资源管理器 | 自包含监控功能（门面 + 监控器 + 监控面板，`resource_manager/` 文件夹）：只向下读取，不与上层交流（不接收业务层信号、不回传成果调度器） |
| 显示模块 | 从内存读取模块获取数据，向成果调度器返回数据 |

### 3.3 执行模块 (ExecutionModule)

| 组件 | 职责 |
| --- | --- |
| 一次性计算 (OneShotCompute) | 一次性计算任务（异步执行）；位于执行模块 `one_shot_compute/` 文件夹，对应 `ComputationModule`（`run_oneshot`） |
| STL 导入模块 | 与一次性计算同处 `one_shot_compute/` 文件夹；块由服务管理器经外部动态内存管理器任务化分配；在一次性计算中用 trimesh 解析 STL，处理结果经线程处理器直写动态内存块（写入前校验许可）；显示取数经显示模块异步从内存读回（`display_async` → 读取模块 → 线程处理器），回传成果调度器 |
| 周期仿真步进 | 周期仿真（含仿真定时器，定时触发） |
| 网络/硬件通信模块 | 异步收发外部数据 |

### 3.4 线程处理器 (ThreadProcessor)

统一异步执行入口。计算模块、通信模块、内存读取 / 写入模块均提交到线程处理器异步执行；线程处理器处理结果并写入动态内存块需先经动态内存管理器许可。由服务管理器直接管理。

---

## 4. 服务层内部关系

| 信号 | 方向 | 说明 |
| --- | --- | --- |
| 调度 | 服务管理器 → 内存访问模块 | 调度内存访问 |
| 调度（stl_import） | 服务管理器 → STL 导入模块 | 分发 STL 导入任务 |
| 调动 / 管理 | 服务管理器 → 执行模块 | 调动执行任务 |
| 取消信号 | 服务管理器 → 执行模块 | 取消信号下行，中断任务 |
| 进度 / 错误 | 执行模块 → 服务管理器 | 回传进度与错误 |
| 管理 | 服务管理器 → 线程处理器 | 直接管理线程池 |
| 调用读取（监控） | 资源管理器（监控器） → 内存读取模块 | 触发读取 |
| 获取数据 | 显示模块 → 内存读取模块 | 取数 |
| 处理结果落地 | STL 导入模块 → 动态内存块 | 线程处理器直写（写入前校验许可，不回投线程池） |
| 解析 STL（trimesh） | STL 导入模块 → 一次性计算 | 在线程处理器上解析 STL 为网格 |
| 显示取数回传 | 显示模块 → 成果调度器 | 经读取模块异步从内存取数（`display_async`，不阻塞作业） |
| 异步计算 | 一次性计算 → 线程处理器 | 提交计算任务 |
| 异步仿真 | 周期仿真步进 → 线程处理器 | 提交仿真任务 |
| 定时触发 | 仿真定时器 → 周期仿真步进 | 触发仿真节拍 |
| 异步执行 | 网络/硬件通信模块 → 线程处理器 | 提交通信任务 |
| 异步读取 | 内存读取模块 → 线程处理器 | 提交读取任务 |
| 异步写入 | 内存写入模块 → 线程处理器 | 提交写入任务 |

---

## 5. 边界契约

### 5.1 上游（业务层）

| 信号 | 方向 | 说明 |
| --- | --- | --- |
| 信号 / 取消信号 | 业务调度器（服务调度器）→ 服务管理器 | 下发任务 / 取消 |
| 返回数据 | 显示模块 → 成果调度器 | 上报成果数据 |

### 5.2 下游（核心区）

| 信号 | 方向 | 说明 |
| --- | --- | --- |
| 发送任务（含任务化分配） | 服务管理器 → 外部动态内存管理器 | 下发任务 / 分配任务（`receive_task`：登记 + 建块） |
| 返回任务管理情况 | 外部动态内存管理器 → 服务管理器 | 回传状态 |
| 处理结果 / 读写（经许可） | 线程处理器 → 动态内存块 | 处理结果落地到动态内存 |
| 许可 | 动态内存管理器 → 线程处理器 | 授权访问 |

---

## 6. 与总体架构的对应关系

| 总体架构组件 | 服务层组件 | 说明 |
| --- | --- | --- |
| 服务管理器 | 服务管理器 | 服务层总入口 |
| 内存访问模块 | 内存读取 / 写入 / 资源 / 显示模块 | 保持一致 |
| 执行模块 | 计算模块（含 STL 导入）+ 网络/硬件通信模块 | 保持一致 |
| 计算模块 | 一次性计算（one_shot_compute/，含 STL 导入）+ 周期仿真步进（含仿真定时器） | 细化为子模块 |
| 线程处理器 | 线程处理器 | 统一异步执行 |

---

## 7. 代码文件结构（已实现）

```
src/service/
├── service_architecture.pu        # 服务层架构图
├── service_architecture.md        # 本解释文档
├── service_manager.py             # 服务管理器（总入口）
├── memory_access/                 # 内存访问模块
│   ├── __init__.py
│   ├── memory_read_module.py      # 内存读取模块
│   ├── memory_write_module.py     # 内存写入模块
│   ├── resource_manager/          # 资源管理器（自包含监控：门面 + 监控器 + 监控面板）
│   │   ├── __init__.py
│   │   ├── resource_manager.py    # 资源管理器（门面：monitor / snapshot / create_panel）
│   │   ├── monitor.py             # 监控器（监控读取，静默模式支持）
│   │   ├── resource_monitor_panel.py / .ui  # 资源监控面板（自包含 UI，惰性加载）
│   │   └── resource_manager_design.md / .pu  # 设计文档
│   └── display_module.py          # 显示模块
└── execution/                     # 执行模块
    ├── __init__.py
    ├── thread_processor.py        # 线程处理器（统一异步执行）
    ├── one_shot_compute/          # 一次性计算（计算模块）
    │   ├── __init__.py
    │   ├── computation_module.py  # 一次性计算（ComputationModule / run_oneshot）
    │   └── stl_import_module.py   # STL 导入模块（trimesh 解析 + 存入动态内存）
    ├── simulation_timer.py        # 仿真定时器
    ├── simulation_step.py         # 周期仿真步进
    └── network_hardware_comm.py   # 网络 / 硬件通信模块
```

> 说明：代码结构遵循核心区惯例（模块直接位于层目录下）。**一次性计算** 与 **STL 导入模块** 独立位于执行模块下的 `one_shot_compute/` 文件夹（对应架构「计算模块 → 一次性计算」）。服务管理器通过 `receive_signal(task_id, kind, ...)` 接收业务层信号并分发到对应模块，信号类型包括 `compute` / `stl_import` / `simulation_start` / `simulation_stop` / `simulation_step` / `comm_send` / `allocate` / `read` / `write` / `display`。其中 `stl_import` 由服务管理器先经**外部动态内存管理器**任务化下发块分配（`receive_task`：登记任务 + 同步建块），再交 **STL 导入模块**（`one_shot_compute/`）执行：在一次性计算中用 **trimesh** 解析 STL → 处理结果经线程处理器**直写**动态内存块（写入前校验许可）→ 经显示模块异步从内存读回（`display_async`）回传成果调度器显示。**资源管理器**（`resource_manager/` 文件夹）为**自包含监控功能**（门面 + 监控器 + 监控面板）：只向下读取（块元数据直读核心层，标签值经监控器 → 读取模块 → 线程处理器），不与上层交流；块分配不经资源管理器，块释放无服务层信号入口（核心层 `deallocate` 提供）。

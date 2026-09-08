# 资源管理器 (ResourceManager) 设计解释

## 1. 文件作用

| 文件 | 说明 |
| --- | --- |
| `resource_manager_design.pu` | 资源管理器设计图（PlantUML 源文件） |
| `resource_manager_design.md` | 本文件，资源管理器设计解释 |
| `resource_manager.py` | 资源管理器（门面）：monitor / snapshot / create_panel |
| `monitor.py` | 监控器：经内存读取模块读取块内数据 |
| `resource_monitor_panel.py` / `.ui` | 资源监控面板：自包含 UI（周期轮询快照，表格展示文件名 / 状态；选中行输出模型 PCA） |

## 2. 定位

资源管理器是服务层内存访问模块的子组件，**自包含的动态内存监控功能**：
监控器 + 监控面板同处 `resource_manager/` 文件夹，整个功能**不与上层交流**
（不接收业务层信号、不回传成果调度器），只向下读取（核心层）。

**块分配 / 释放均不属于资源管理器职责**：
- 分配由服务管理器经外部动态内存管理器任务化下发（`receive_task`，见功能一）；
- 释放由核心层动态内存管理器提供（`deallocate`），不经信号链与本模块。

## 3. 职责组成

| 组件 | 文件 | 职责 | 协作对象 |
| --- | --- | --- | --- |
| 门面 (ResourceManager) | `resource_manager.py` | `monitor`（监控读取）/ `snapshot`（快照）/ `create_panel`（UI 工厂） | — |
| 监控器 (Monitor) | `monitor.py` | 经读取模块读取块内标签值（支持静默） | 内存读取模块 |
| 监控面板 (ResourceMonitorPanel) | `resource_monitor_panel.py/.ui` | QTimer 周期轮询快照，表格展示（文件名 / 状态），选中行输出 PCA（主轴 / 方差 / 质心） | 门面 `snapshot` |

## 4. 协作关系

```
门面 create_panel ──绑定 snapshot──▶ 资源监控面板（QTimer 周期轮询）
门面 snapshot ──块元数据直读──▶ 核心层动态内存管理器（block_names / get_block / keys）
门面 snapshot ──monitor(静默)──▶ 监控器 ──read──▶ 内存读取模块 ──▶ 线程处理器（许可校验）──▶ 动态内存块
装配层（main.py）──嵌入主窗口停靠位 + start()──▶ 面板（仅装配，数据不经上层）
```

## 5. 关键点

- **只向下读取，不与上层交流**：监控链路不接收业务层信号、不经成果调度器回传；面板经装配层嵌入主窗口（仅布局装配，数据路径完全在包内）。
- **快照两级取数**：块元数据（名称 / 版本 / 状态 / 标签树）直读核心层（RLock 保护）；标签值经监控器 → 读取模块 → 线程处理器（许可校验，静默模式 `log_event=False`）。
- **UI 惰性加载**：`create_panel` 在无 PySide6 环境时返回 `None`（服务层不硬依赖 Qt）；包 `__init__` 不导入面板模块。
- **分配 / 释放不在职责内**：分配走服务管理器 → 外部动态内存管理器任务通道；释放由核心层 `deallocate` 提供。
- **门面经 `monitor_component` 属性暴露监控器**：避开与同名方法 `monitor()` 冲突。

# 资源管理器 (ResourceManager) 设计解释

## 1. 文件作用

| 文件 | 说明 |
| --- | --- |
| `resource_manager_design.pu` | 资源管理器设计图（PlantUML 源文件） |
| `resource_manager_design.md` | 本文件，资源管理器设计解释 |
| `resource_manager.py` | 资源管理器（门面）：monitor / snapshot |
| `monitor.py` | 监控器：经内存读取模块读取块内数据 |

监控 UI 不在本包：资源监控面板位于交互层 `interaction/gui/`（主窗口视图菜单勾选显示）。

## 2. 定位

资源管理器是服务层内存访问模块的子组件，提供**动态内存监控**：
`resource_monitor` 信号（交互层面板周期发起，经业务层）触发生成快照，
快照沿成果通路（显示模块 → 成果调度器 → 输出交互器 → Qt 信号）回传面板。

**块分配 / 释放均不属于资源管理器职责**：
- 分配由服务管理器经外部动态内存管理器任务化下发（`receive_task`，见功能一）；
- 释放由核心层动态内存管理器提供（`deallocate`），不经信号链与本模块。

## 3. 职责组成

| 组件 | 文件 | 职责 | 协作对象 |
| --- | --- | --- | --- |
| 门面 (ResourceManager) | `resource_manager.py` | `monitor`（监控读取）/ `snapshot`（快照） | 服务管理器（信号触发） |
| 监控器 (Monitor) | `monitor.py` | 经读取模块读取块内标签值（支持静默） | 内存读取模块 |

## 4. 协作关系

```
面板（交互层，视图菜单勾选显示）──QTimer 周期──▶ 输入交互器 ──resource_monitor 信号──▶ 业务层 ──▶ 服务管理器
服务管理器 ──snapshot()──▶ 门面 ──块元数据直读──▶ 核心层动态内存管理器（block_names / get_block / keys）
门面 snapshot ──monitor(静默)──▶ 监控器 ──read──▶ 内存读取模块 ──▶ 线程处理器（许可校验）──▶ 动态内存块
门面快照 ──显示模块 dispatch_result──▶ 成果调度器 ──▶ 输出交互器 ──▶ 显示 ──Qt 信号──▶ 主窗口 ──转发──▶ 面板
```

## 5. 关键点

- **分层闭环**：面板（交互层）周期请求 → 业务层 resource_monitor 信号 → 服务层快照 → 成果通路回传面板——为后续资源管理功能（如面板触发的块操作）保留完整管道。
- **UI 在交互层**：面板位于 `interaction/gui/`，服务层不依赖 Qt；快照数据契约 `list[dict]`（block / version / closed / items）不变。
- **两级取数**：块元数据（名称 / 版本 / 状态 / 标签树）直读核心层（RLock 保护）；标签值经监控器 → 读取模块 → 线程处理器（许可校验，静默模式 `log_event=False`）。
- **分配 / 释放不在职责内**：分配走服务管理器 → 外部动态内存管理器任务通道；释放由核心层 `deallocate` 提供。
- **门面经 `monitor_component` 属性暴露监控器**：避开与同名方法 `monitor()` 冲突。
